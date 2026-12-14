-- Full-snapshot PostgreSQL comparator, installed only in the disposable benchmark cluster.
CREATE SCHEMA bench_snapshot;

CREATE TABLE bench_snapshot.model (
    id uuid PRIMARY KEY,
    offsets bigint[] NOT NULL, labels bigint[] NOT NULL, edges bigint[] NOT NULL,
    lo bigint[] NOT NULL, hi bigint[] NOT NULL, model_hash bytea NOT NULL CHECK (octet_length(model_hash) = 32),
    version bigint NOT NULL DEFAULT -1, root bytea NOT NULL CHECK (octet_length(root) = 32)
);

CREATE TABLE bench_snapshot.version (
    id uuid NOT NULL REFERENCES bench_snapshot.model(id), version bigint NOT NULL CHECK (version >= 0),
    root bytea NOT NULL CHECK (octet_length(root) = 32), parent bytea NOT NULL CHECK (octet_length(parent) = 32),
    costs bigint[] NOT NULL, rl bigint[] NOT NULL, rh bigint[] NOT NULL,
    packets bytea[] NOT NULL CHECK (cardinality(packets) BETWEEN 1 AND 65),
    PRIMARY KEY (id,version), UNIQUE (id,root)
);

CREATE FUNCTION bench_snapshot.hash_model(o bigint[], x bigint[], e bigint[], l bigint[], h bigint[])
RETURNS bytea LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT sha256('\x4d'::bytea || phydb_evidence._pack(
        ARRAY[cardinality(l),cardinality(x),cardinality(e)/4]::bigint[] || o || x || e || l || h))
$$;

CREATE FUNCTION bench_snapshot.hash_version(v bigint, parent bytea, model_hash bytea, f bigint[],
                                            rl bigint[], rh bigint[], packets bytea[])
RETURNS bytea LANGUAGE sql IMMUTABLE STRICT AS $$
    SELECT sha256(convert_to('PHYDB-SNAPSHOT-1','UTF8') || parent || model_hash ||
           phydb_evidence._pack(ARRAY[v,cardinality(f),cardinality(rl),cardinality(packets)]::bigint[] || f || rl || rh) ||
           (SELECT string_agg(phydb_evidence._pack(ARRAY[octet_length(p)]::bigint[]) || p, ''::bytea ORDER BY ord)
            FROM unnest(packets) WITH ORDINALITY AS u(p,ord)))
$$;

CREATE FUNCTION bench_snapshot.publish(model_id uuid, expected bytea,
    o bigint[], x bigint[], f bigint[], e bigint[], l bigint[], h bigint[], rl bigint[], rh bigint[])
RETURNS bytea LANGUAGE plpgsql VOLATILE AS $$
DECLARE
    model bench_snapshot.model;
    model_hash83 bytea := bench_snapshot.hash_model(o,x,e,l,h);
    result_root bytea;
    packets83 bytea[];
    checked boolean;
    variables integer := cardinality(l);
BEGIN
    IF expected = phydb_evidence._zero() THEN
        INSERT INTO bench_snapshot.model (id,offsets,labels,edges,lo,hi,model_hash,root)
        VALUES (model_id,o,x,e,l,h,model_hash83,expected) ON CONFLICT (id) DO NOTHING;
    END IF;
    SELECT m.* INTO STRICT model FROM bench_snapshot.model m WHERE m.id = model_id FOR UPDATE;
    IF model.root <> expected OR model.model_hash <> model_hash83 OR
       (model.offsets,model.labels,model.edges,model.lo,model.hi) IS DISTINCT FROM (o,x,e,l,h) THEN
        RAISE EXCEPTION 'stale snapshot head or model mismatch';
    END IF;

    SELECT array_agg(phydb_evidence._pack(q.packet) ORDER BY q.query_index),
           bool_and(phydb_verify(o,x,f,e,
                 CASE WHEN q.query_index = 0 THEN l ELSE rl[(q.query_index-1)*variables+1:q.query_index*variables] END,
                 CASE WHEN q.query_index = 0 THEN h ELSE rh[(q.query_index-1)*variables+1:q.query_index*variables] END,
                 q.packet))
    INTO packets83, checked FROM phydb_solve_batch(o,x,f,e,l,h,rl,rh) AS q;
    IF checked IS DISTINCT FROM true THEN RAISE EXCEPTION 'snapshot certificate rejected'; END IF;

    result_root := bench_snapshot.hash_version(model.version + 1,expected,model.model_hash,f,rl,rh,packets83);
    INSERT INTO bench_snapshot.version VALUES (model_id,model.version + 1,result_root,expected,f,rl,rh,packets83);
    UPDATE bench_snapshot.model AS m SET version = model.version + 1, root = result_root WHERE m.id = model_id;
    RETURN result_root;
END;
$$;

CREATE FUNCTION bench_snapshot.result_at(model_id uuid, trusted_root bytea, query_index integer)
RETURNS bigint[] LANGUAGE plpgsql STABLE AS $$
DECLARE
    model bench_snapshot.model;
    entry bench_snapshot.version;
    variables integer;
    restricted_lo bigint[];
    restricted_hi bigint[];
    header bigint[];
    wanted bigint[];
BEGIN
    SELECT m.* INTO STRICT model FROM bench_snapshot.model m WHERE m.id = model_id;
    SELECT v.* INTO STRICT entry FROM bench_snapshot.version v WHERE v.id = model_id AND v.root = trusted_root;
    IF model.model_hash <> bench_snapshot.hash_model(model.offsets,model.labels,model.edges,model.lo,model.hi) OR
       entry.root <> bench_snapshot.hash_version(entry.version,entry.parent,model.model_hash,
                                                 entry.costs,entry.rl,entry.rh,entry.packets) THEN
        RAISE EXCEPTION 'snapshot does not match trusted root';
    END IF;
    variables := cardinality(model.lo);
    IF query_index NOT BETWEEN 0 AND cardinality(entry.packets) - 1 OR
       cardinality(entry.rl) <> (cardinality(entry.packets) - 1) * variables OR
       cardinality(entry.rl) <> cardinality(entry.rh) THEN
        RAISE EXCEPTION 'snapshot bundle dimensions disagree';
    END IF;
    FOR i IN 0..cardinality(entry.packets) - 1 LOOP
        IF i = 0 THEN
            restricted_lo := model.lo;
            restricted_hi := model.hi;
        ELSE
            restricted_lo := entry.rl[(i-1)*variables+1:i*variables];
            restricted_hi := entry.rh[(i-1)*variables+1:i*variables];
            IF NOT phydb_evidence._nested(restricted_lo, restricted_hi,
                    ROW(variables,cardinality(model.labels),model.offsets,model.labels,model.edges,model.lo,model.hi)::phydb_evidence._model) THEN
                RAISE EXCEPTION 'snapshot restriction is outside base box';
            END IF;
        END IF;
        header := phydb_result(model.offsets,model.labels,entry.costs,model.edges,
                              restricted_lo,restricted_hi,phydb_evidence._unpack(entry.packets[i+1]));
        IF i = query_index THEN wanted := header; END IF;
    END LOOP;
    RETURN wanted;
END;
$$;

CREATE FUNCTION bench_snapshot.audit(model_id uuid, trusted_head bytea, trusted_earliest bigint)
RETURNS bigint LANGUAGE plpgsql STABLE AS $$
DECLARE
    model bench_snapshot.model;
    entry bench_snapshot.version;
    cursor_root bytea := trusted_head;
    audited bigint := 0;
BEGIN
    SELECT m.* INTO STRICT model FROM bench_snapshot.model m WHERE m.id = model_id;
    IF model.root <> trusted_head OR trusted_earliest <> 0 OR
       (SELECT count(*) FROM bench_snapshot.version v WHERE v.id = model_id) <> model.version + 1 THEN
        RAISE EXCEPTION 'snapshot audit pins disagree';
    END IF;
    FOR entry IN SELECT v.* FROM bench_snapshot.version v WHERE v.id = model_id ORDER BY v.version DESC LOOP
        IF entry.root <> cursor_root OR entry.version <> model.version - audited THEN
            RAISE EXCEPTION 'snapshot history chain disagrees';
        END IF;
        PERFORM bench_snapshot.result_at(model_id,entry.root,0);
        cursor_root := entry.parent;
        audited := audited + 1;
    END LOOP;
    IF cursor_root <> phydb_evidence._zero() THEN RAISE EXCEPTION 'snapshot has invalid genesis'; END IF;
    RETURN audited;
END;
$$;

CREATE FUNCTION bench_snapshot.enumerate_exact(o bigint[], x bigint[], f bigint[], e bigint[], l bigint[], h bigint[])
RETURNS TABLE(objective bigint, ranks bigint[]) LANGUAGE sql STABLE AS $$
    WITH RECURSIVE assignments(i, ranks, unary_cost) AS (
        SELECT 1, ARRAY[]::bigint[], 0::bigint
        UNION ALL
        SELECT a.i + 1, a.ranks || rank, a.unary_cost + f[(o[a.i] + rank + 1)::integer]
        FROM assignments AS a
        CROSS JOIN LATERAL generate_series(l[a.i], h[a.i]) AS rank
        WHERE a.i <= cardinality(l)
    )
    SELECT a.unary_cost + coalesce(c.penalty,0)::bigint AS objective, a.ranks
    FROM assignments AS a
    CROSS JOIN LATERAL (
        SELECT sum(d.distance * e[j+3]) AS penalty, bool_and(d.distance <= e[j+2]) AS feasible
        FROM generate_series(1, cardinality(e), 4) AS j
        CROSS JOIN LATERAL (VALUES (abs(
            x[(o[(e[j]+1)::integer] + a.ranks[(e[j]+1)::integer] + 1)::integer] -
            x[(o[(e[j+1]+1)::integer] + a.ranks[(e[j+1]+1)::integer] + 1)::integer]
        ))) AS d(distance)
    ) AS c
    WHERE a.i = cardinality(l) + 1 AND coalesce(c.feasible,true)
    ORDER BY objective, a.ranks LIMIT 1
$$;
