-- R09 experimental packed snapshot. The exact bench_snapshot root is reproduced on read.
CREATE SCHEMA bench_packed;
REVOKE ALL ON SCHEMA bench_packed FROM PUBLIC;

CREATE TABLE bench_packed.model (LIKE bench_snapshot.model INCLUDING ALL, adaptive boolean NOT NULL);
CREATE TABLE bench_packed.version (
    id uuid NOT NULL REFERENCES bench_packed.model(id),
    version bigint NOT NULL CHECK (version >= 0),
    root bytea NOT NULL CHECK (octet_length(root) = 32),
    parent bytea NOT NULL CHECK (octet_length(parent) = 32),
    mode text NOT NULL CHECK (mode IN ('full','sparse','blocks','reuse')),
    depth integer NOT NULL CHECK (depth BETWEEN 0 AND 6),
    costs bytea NOT NULL, cost_size integer NOT NULL,
    rl bigint[] NOT NULL, rh bigint[] NOT NULL,
    packet_data bytea NOT NULL, packet_size integer NOT NULL, packet_count integer NOT NULL CHECK (packet_count BETWEEN 1 AND 65),
    reused_proof boolean NOT NULL,
    PRIMARY KEY (id,version), UNIQUE (id,root),
    CHECK ((mode = 'full') = (depth = 0)),
    CHECK (packet_size <> 0 OR (reused_proof AND octet_length(packet_data) = 0))
);

CREATE TYPE bench_packed.encoding AS (bytes bytea, size integer);
CREATE FUNCTION bench_packed._fast_deflate(bytea) RETURNS bytea
AS '$libdir/phydb_evidence','phydb_deflate83_fast' LANGUAGE C IMMUTABLE STRICT;

CREATE FUNCTION bench_packed._encode(raw bytea, fast boolean DEFAULT false) RETURNS bench_packed.encoding
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    n integer := octet_length(raw);
    encoded bytea;
BEGIN
    IF n BETWEEN 64 AND 33554432 THEN
        encoded := CASE WHEN fast THEN bench_packed._fast_deflate(raw) ELSE phydb_evidence._deflate(raw) END;
    END IF;
    IF encoded IS NOT NULL THEN RETURN ROW(encoded, n)::bench_packed.encoding; END IF;
    RETURN ROW(raw, -n)::bench_packed.encoding;
END;
$$;

CREATE FUNCTION bench_packed._decode(payload bytea, raw_size integer) RETURNS bytea
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF raw_size > 0 THEN RETURN phydb_evidence._inflate(payload, raw_size); END IF;
    IF -raw_size <> octet_length(payload) THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'invalid packed payload size';
    END IF;
    RETURN payload;
END;
$$;

CREATE FUNCTION bench_packed._cost_vector(entry bench_packed.version, width integer)
RETURNS bigint[] LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    base bench_packed.version;
    costs83 bigint[];
    patch bigint[] := phydb_evidence._unpack(bench_packed._decode(entry.costs, entry.cost_size));
    pos integer := 1;
    offset83 integer;
    span integer;
    previous_end integer := 0;
BEGIN
    IF entry.mode = 'full' THEN
        IF cardinality(patch) <> width OR entry.depth <> 0 THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'invalid packed full cost vector';
        END IF;
        RETURN patch;
    END IF;
    SELECT v.* INTO STRICT base FROM bench_packed.version AS v
    WHERE v.id = entry.id AND v.version = entry.version - 1 AND v.root = entry.parent;
    IF entry.depth <> base.depth + 1 OR cardinality(patch) = 0 AND entry.mode <> 'reuse' OR
       cardinality(patch) <> 0 AND entry.mode = 'reuse' THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'invalid packed cost reference';
    END IF;
    costs83 := bench_packed._cost_vector(base, width);
    WHILE pos <= cardinality(patch) LOOP
        IF NOT coalesce(patch[pos] BETWEEN previous_end + 1 AND width
                        AND patch[pos+1] BETWEEN 1 AND width - patch[pos] + 1, false) THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'invalid cost patch geometry';
        END IF;
        offset83 := patch[pos]; span := patch[pos+1];
        IF pos + span + 1 > cardinality(patch) THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'truncated cost patch';
        END IF;
        costs83[offset83:offset83 + span - 1] := patch[pos + 2:pos + span + 1];
        previous_end := offset83 + span - 1;
        pos := pos + span + 2;
    END LOOP;
    RETURN costs83;
END;
$$;

CREATE FUNCTION bench_packed._patch(before83 bigint[], after83 bigint[], block83 integer) RETURNS bigint[]
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    pos integer := 1;
    stop83 integer;
    patch bigint[] := ARRAY[]::bigint[];
BEGIN
    WHILE pos <= cardinality(after83) LOOP
        stop83 := least(pos + block83 - 1, cardinality(after83));
        IF before83[pos:stop83] IS DISTINCT FROM after83[pos:stop83] THEN
            patch := patch || ARRAY[pos,stop83 - pos + 1]::bigint[] || after83[pos:stop83];
        END IF;
        pos := stop83 + 1;
    END LOOP;
    RETURN patch;
END;
$$;

CREATE FUNCTION bench_packed._pack_packets(packets bytea[]) RETURNS bytea
LANGUAGE sql IMMUTABLE STRICT SET search_path = pg_catalog, pg_temp AS $$
    SELECT string_agg(phydb_evidence._pack(ARRAY[octet_length(p)::bigint]) || p, ''::bytea ORDER BY ord)
    FROM unnest(packets) WITH ORDINALITY AS u(p,ord)
$$;

CREATE FUNCTION bench_packed._unpack_packets(raw bytea, expected integer) RETURNS bytea[]
LANGUAGE plpgsql IMMUTABLE STRICT SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    pos integer := 1;
    span bigint;
    packets bytea[] := ARRAY[]::bytea[];
BEGIN
    FOR i IN 1..expected LOOP
        IF pos + 7 > octet_length(raw) THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'truncated packet frame';
        END IF;
        span := (phydb_evidence._unpack(substring(raw, pos, 8)))[1];
        IF span NOT BETWEEN 16 AND least(33554432, octet_length(raw) - pos - 7) OR span % 8 <> 0 THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'invalid packed certificate length';
        END IF;
        packets := array_append(packets, substring(raw, pos + 8, span::integer));
        pos := pos + 8 + span;
    END LOOP;
    IF pos <> octet_length(raw) + 1 THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'extra bytes after packed certificates';
    END IF;
    RETURN packets;
END;
$$;

CREATE FUNCTION bench_packed._hash_version_frame(v bigint, parent bytea, model_hash bytea, f bigint[],
                                                  rl bigint[], rh bigint[], n integer, raw bytea)
RETURNS bytea LANGUAGE sql IMMUTABLE STRICT SET search_path = pg_catalog, pg_temp AS $$
    SELECT sha256(convert_to('PHYDB-SNAPSHOT-1','UTF8') || parent || model_hash ||
           phydb_evidence._pack(ARRAY[v,cardinality(f),cardinality(rl),n]::bigint[] || f || rl || rh) || raw)
$$;

-- A reference can point only to a materialized frame in the immediate parent.
-- The consuming version still authenticates the full frame and its own query box.
CREATE FUNCTION bench_packed._packet_frame(entry bench_packed.version) RETURNS bytea
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    previous bench_packed.version;
BEGIN
    IF entry.packet_size <> 0 THEN
        RETURN bench_packed._decode(entry.packet_data, entry.packet_size);
    END IF;
    SELECT v.* INTO STRICT previous FROM bench_packed.version AS v
     WHERE v.id = entry.id AND v.version = entry.version - 1 AND v.root = entry.parent;
    IF previous.packet_size = 0 OR previous.packet_count <> entry.packet_count THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'invalid packed packet reference';
    END IF;
    RETURN bench_packed._decode(previous.packet_data, previous.packet_size);
END;
$$;


CREATE FUNCTION bench_packed.publish(model_id uuid, expected bytea,
    o bigint[], x bigint[], f bigint[], e bigint[], l bigint[], h bigint[], rl bigint[], rh bigint[], adaptive_mode boolean, reuse_native_check boolean DEFAULT false, fast_encoding boolean DEFAULT false, proof_reuse boolean DEFAULT false)
RETURNS bytea LANGUAGE plpgsql VOLATILE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    model bench_packed.model;
    previous bench_packed.version;
    model_hash83 bytea := bench_snapshot.hash_model(o,x,e,l,h);
    result_root bytea;
    packets83 bytea[];
    checked boolean;
    variables integer := cardinality(l);
    mode83 text := 'full';
    depth83 integer := 0;
    best bench_packed.encoding := bench_packed._encode(phydb_evidence._pack(f));
    encoded bench_packed.encoding;
    encoded_packets bench_packed.encoding;
    prior_costs bigint[];
    delta bigint[];
    score integer := octet_length(best.bytes);
    debt integer;
    packet_frame bytea;
    reused83 boolean := false;
    packet_count83 integer;
    step integer;
BEGIN
    IF expected = phydb_evidence._zero() THEN
        INSERT INTO bench_packed.model (id,offsets,labels,edges,lo,hi,model_hash,root,adaptive)
        VALUES (model_id,o,x,e,l,h,model_hash83,expected,adaptive_mode) ON CONFLICT (id) DO NOTHING;
    END IF;
    SELECT m.* INTO STRICT model FROM bench_packed.model m WHERE m.id = model_id FOR UPDATE;
    IF model.root IS DISTINCT FROM expected OR model.model_hash IS DISTINCT FROM model_hash83 OR
       model.adaptive IS DISTINCT FROM adaptive_mode OR
       (model.offsets,model.labels,model.edges,model.lo,model.hi) IS DISTINCT FROM (o,x,e,l,h) THEN
        RAISE EXCEPTION USING ERRCODE = '40001', MESSAGE = 'stale packed snapshot head or model mismatch';
    END IF;
    IF proof_reuse AND model.version >= 0 THEN
        SELECT v.* INTO STRICT previous FROM bench_packed.version AS v
        WHERE v.id = model_id AND v.version = model.version AND v.root = expected;
        prior_costs := bench_packed._cost_vector(previous,cardinality(f));
        IF previous.rl = rl AND previous.rh = rh AND prior_costs = f THEN
            -- The caller cannot nominate a proof. The locked predecessor binds the same full input and proof bundle.
            packet_frame := bench_packed._packet_frame(previous);
            PERFORM bench_packed._verify(model, previous, 0, prior_costs, packet_frame);
            packet_count83 := previous.packet_count;
            reused83 := true;
            checked := true;
        END IF;
    END IF;
    IF NOT reused83 THEN
        IF reuse_native_check THEN
            -- p84_solve validates every emitted packet inside the trusted SQL solver.
            SELECT array_agg(phydb_evidence._pack(q.packet) ORDER BY q.query_index)
              INTO packets83 FROM public.phydb_solve_batch(o,x,f,e,l,h,rl,rh) AS q;
            checked := cardinality(packets83) = 1 + coalesce(cardinality(rl),0) / variables;
        ELSE
            SELECT array_agg(phydb_evidence._pack(q.packet) ORDER BY q.query_index),
                   bool_and(public.phydb_verify(o,x,f,e,
                     CASE WHEN q.query_index = 0 THEN l ELSE rl[(q.query_index-1)*variables+1:q.query_index*variables] END,
                     CASE WHEN q.query_index = 0 THEN h ELSE rh[(q.query_index-1)*variables+1:q.query_index*variables] END,
                     q.packet))
              INTO packets83, checked FROM public.phydb_solve_batch(o,x,f,e,l,h,rl,rh) AS q;
        END IF;
    END IF;
    IF checked IS DISTINCT FROM true THEN RAISE EXCEPTION 'packed snapshot certificate rejected'; END IF;

    IF adaptive_mode AND model.version >= 0 THEN
        SELECT v.* INTO STRICT previous FROM bench_packed.version AS v WHERE v.id = model_id AND v.version = model.version;
        IF previous.depth < 6 THEN
            prior_costs := bench_packed._cost_vector(previous, cardinality(f));
            debt := 16 * (previous.depth + 1);
            IF prior_costs = f AND debt < score THEN
                mode83 := 'reuse'; best := ROW(''::bytea, 0);
            ELSIF prior_costs <> f THEN
                FOREACH step IN ARRAY ARRAY[1,16] LOOP
                    delta := bench_packed._patch(prior_costs, f, step);
                    IF cardinality(delta) <= cardinality(f) THEN
                        encoded := bench_packed._encode(phydb_evidence._pack(delta));
                        IF octet_length(encoded.bytes) + debt < score THEN
                            score := octet_length(encoded.bytes) + debt;
                            mode83 := CASE WHEN step = 1 THEN 'sparse' ELSE 'blocks' END;
                            best := encoded;
                        END IF;
                    END IF;
                END LOOP;
            END IF;
            IF mode83 <> 'full' THEN depth83 := previous.depth + 1; END IF;
        END IF;
    END IF;
    IF NOT reused83 THEN
        packet_count83 := cardinality(packets83);
        packet_frame := bench_packed._pack_packets(packets83);
    END IF;
    IF reused83 AND previous.packet_size <> 0 THEN
        encoded_packets := ROW(''::bytea, 0);
    ELSE
        encoded_packets := bench_packed._encode(packet_frame, fast_encoding);
    END IF;
    result_root := bench_packed._hash_version_frame(model.version + 1,expected,model.model_hash,f,rl,rh,packet_count83,packet_frame);
    INSERT INTO bench_packed.version VALUES (model_id,model.version + 1,result_root,expected,mode83,depth83,
            best.bytes,best.size,rl,rh,encoded_packets.bytes,encoded_packets.size,packet_count83,reused83);
    UPDATE bench_packed.model AS m SET version = model.version + 1, root = result_root WHERE m.id = model_id;
    RETURN result_root;
END;
$$;

CREATE FUNCTION bench_packed._verify(model bench_packed.model, entry bench_packed.version, query_index integer,
                                    f bigint[], frame bytea)
RETURNS bigint[] LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    packets bytea[] := bench_packed._unpack_packets(frame, entry.packet_count);
    n integer := cardinality(model.lo);
    lo bigint[];
    hi bigint[];
    header bigint[];
    answer bigint[];
BEGIN
    IF query_index NOT BETWEEN 0 AND cardinality(packets) - 1 OR
       cardinality(entry.rl) <> (cardinality(packets) - 1) * n OR cardinality(entry.rl) <> cardinality(entry.rh) OR
       model.model_hash IS DISTINCT FROM bench_snapshot.hash_model(model.offsets,model.labels,model.edges,model.lo,model.hi) OR
       entry.root IS DISTINCT FROM bench_packed._hash_version_frame(entry.version,entry.parent,model.model_hash,f,entry.rl,entry.rh,entry.packet_count,frame) THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'packed snapshot is inconsistent';
    END IF;
    FOR i IN 0..cardinality(packets) - 1 LOOP
        lo := CASE WHEN i = 0 THEN model.lo ELSE entry.rl[(i-1)*n+1:i*n] END;
        hi := CASE WHEN i = 0 THEN model.hi ELSE entry.rh[(i-1)*n+1:i*n] END;
        IF NOT phydb_evidence._nested(lo, hi, ROW(n,cardinality(model.labels),model.offsets,model.labels,model.edges,
                                              model.lo,model.hi)::phydb_evidence._model) THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'packed restriction is outside base box';
        END IF;
        header := public.phydb_result(model.offsets,model.labels,f,model.edges,lo,hi,phydb_evidence._unpack(packets[i+1]));
        IF i = query_index THEN answer := header; END IF;
    END LOOP;
    RETURN answer;
END;
$$;

CREATE FUNCTION bench_packed._inspect(model bench_packed.model, entry bench_packed.version, query_index integer)
RETURNS bigint[] LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT bench_packed._verify(model,entry,query_index,
               bench_packed._cost_vector(entry,cardinality(model.labels)),
               bench_packed._packet_frame(entry))
$$;

CREATE FUNCTION bench_packed.result_at(model_id uuid, trusted_root bytea, query_index integer)
RETURNS bigint[] LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    model bench_packed.model;
    entry bench_packed.version;
BEGIN
    SELECT m.* INTO STRICT model FROM bench_packed.model AS m WHERE m.id = model_id;
    SELECT v.* INTO STRICT entry FROM bench_packed.version AS v WHERE v.id = model_id AND v.root = trusted_root;
    RETURN bench_packed._inspect(model, entry, query_index);
END;
$$;

CREATE FUNCTION bench_packed.audit(model_id uuid, trusted_head bytea, trusted_earliest bigint)
RETURNS bigint LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    model bench_packed.model;
    entry bench_packed.version;
    cursor_root bytea := trusted_head;
    checked bigint := 0;
BEGIN
    SELECT m.* INTO STRICT model FROM bench_packed.model AS m WHERE m.id = model_id;
    IF model.root IS DISTINCT FROM trusted_head OR model.version < 0 OR trusted_earliest IS DISTINCT FROM 0::bigint THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'packed audit pins disagree';
    END IF;
    FOR entry IN SELECT v.* FROM bench_packed.version AS v WHERE v.id = model_id ORDER BY v.version DESC LOOP
        IF entry.root IS DISTINCT FROM cursor_root OR entry.version <> model.version - checked THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'packed snapshot history disagrees';
        END IF;
        PERFORM bench_packed._inspect(model, entry, 0);
        cursor_root := entry.parent;
        checked := checked + 1;
    END LOOP;
    IF cursor_root <> phydb_evidence._zero() OR checked <> model.version + 1 THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'packed snapshot history is incomplete';
    END IF;
    RETURN checked;
END;
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA bench_packed FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA bench_packed FROM PUBLIC;
