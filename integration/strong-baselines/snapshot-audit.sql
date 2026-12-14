-- Comparator only. Keep snapshot roots; single-pass chain authentication
-- and bounded per-statement reuse of fully verified mathematical inputs.
CREATE SCHEMA bench_strong;

CREATE VIEW bench_strong.versions AS
    SELECT false AS packed, v.id,v.version,v.root,v.parent,v.costs,v.rl,v.rh,
           cardinality(v.packets) AS packet_count,bench_packed._pack_packets(v.packets) AS frame
    FROM bench_snapshot.version v
    UNION ALL
    SELECT true, v.id,v.version,v.root,v.parent,
           CASE WHEN v.mode='full' AND v.depth=0
                THEN phydb_evidence._unpack(bench_packed._decode(v.costs,v.cost_size)) END,v.rl,v.rh,
           v.packet_count,CASE WHEN v.packet_size<>0 THEN bench_packed._decode(v.packet_data,v.packet_size) END
    FROM bench_packed.version v;

CREATE FUNCTION bench_strong.audit(model_id uuid, trusted_head bytea,
                                   trusted_earliest bigint, use_packed boolean)
RETURNS TABLE(audited bigint, verified_contexts bigint, cache_hits bigint)
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    m bench_snapshot.model;
    v record;
    cursor_root bytea := trusted_head;
    n integer;
    context_bytes bytea;
    context_key bytea;
    remembered bytea[] := array_fill(NULL::bytea, ARRAY[64]);
    next_slot integer := 1;
    packets bytea[];
    lo bigint[];
    hi bigint[];
BEGIN
    IF use_packed THEN
        SELECT s.id,s.offsets,s.labels,s.edges,s.lo,s.hi,s.model_hash,s.version,s.root
        INTO STRICT m FROM bench_packed.model s WHERE s.id=model_id;
    ELSE
        SELECT s.* INTO STRICT m FROM bench_snapshot.model s WHERE s.id=model_id;
    END IF;
    n := cardinality(m.lo);
    IF m.root IS DISTINCT FROM trusted_head OR m.version < 0 OR trusted_earliest IS DISTINCT FROM 0::bigint THEN
        RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='snapshot audit pins disagree';
    END IF;
    IF m.model_hash IS DISTINCT FROM bench_snapshot.hash_model(m.offsets,m.labels,m.edges,m.lo,m.hi) THEN
        RAISE EXCEPTION USING ERRCODE='XX001', MESSAGE='snapshot model hash disagrees';
    END IF;
    audited := 0;
    verified_contexts := 0;
    cache_hits := 0;
    FOR v IN SELECT s.* FROM bench_strong.versions s
             WHERE s.id=model_id AND s.packed=use_packed ORDER BY s.version DESC LOOP
        IF v.root IS DISTINCT FROM cursor_root OR v.version <> m.version - audited
           OR v.packet_count NOT BETWEEN 1 AND 65 OR v.frame IS NULL
           OR cardinality(v.costs) IS DISTINCT FROM cardinality(m.labels)
           OR cardinality(v.rl) IS DISTINCT FROM (v.packet_count-1)*n
           OR cardinality(v.rh) IS DISTINCT FROM cardinality(v.rl) THEN
            RAISE EXCEPTION USING ERRCODE='XX001', MESSAGE='snapshot audit found invalid chain or bundle dimensions';
        END IF;
        context_bytes := phydb_evidence._pack(ARRAY[cardinality(v.costs),cardinality(v.rl),v.packet_count]::bigint[]
                         || v.costs || v.rl || v.rh) || v.frame;
        IF v.root IS DISTINCT FROM sha256(convert_to('PHYDB-SNAPSHOT-1','UTF8') || v.parent || m.model_hash
                             || phydb_evidence._pack(ARRAY[v.version]) || context_bytes) THEN
            RAISE EXCEPTION USING ERRCODE='XX001', MESSAGE='snapshot version does not authenticate to the trusted root';
        END IF;
        -- The model is authenticated once and is fixed for this invocation.
        -- The key binds every cost, restriction, and certificate byte.
        context_key := sha256(context_bytes);
        IF array_position(remembered,context_key) IS NULL THEN
            packets := bench_packed._unpack_packets(v.frame,v.packet_count);
            FOR i IN 0..v.packet_count-1 LOOP
                lo := CASE WHEN i=0 THEN m.lo ELSE v.rl[(i-1)*n+1:i*n] END;
                hi := CASE WHEN i=0 THEN m.hi ELSE v.rh[(i-1)*n+1:i*n] END;
                IF NOT phydb_evidence._nested(lo,hi,ROW(n,cardinality(m.labels),m.offsets,m.labels,m.edges,
                                                        m.lo,m.hi)::phydb_evidence._model) THEN
                    RAISE EXCEPTION USING ERRCODE='XX001', MESSAGE='snapshot restriction outside base box';
                END IF;
                PERFORM public.phydb_result(m.offsets,m.labels,v.costs,m.edges,
                                            lo,hi,phydb_evidence._unpack(packets[i+1]));
            END LOOP;
            remembered[next_slot] := context_key;
            next_slot := next_slot % cardinality(remembered)+1;
            verified_contexts := verified_contexts+1;
        ELSE
            cache_hits := cache_hits+1;
        END IF;
        cursor_root := v.parent;
        audited := audited+1;
    END LOOP;
    IF cursor_root IS DISTINCT FROM phydb_evidence._zero() OR audited <> m.version+1 THEN
        RAISE EXCEPTION USING ERRCODE='XX001', MESSAGE='snapshot audit found incomplete history';
    END IF;
    RETURN NEXT;
END;
$$;

REVOKE ALL ON SCHEMA bench_strong FROM PUBLIC;

-- Stage independently encoded full snapshots from the existing pinned chain.
-- All costs and proof frames are materialized for every historical version.
INSERT INTO bench_packed.model SELECT m.*,false FROM bench_snapshot.model m;
INSERT INTO bench_packed.version
SELECT v.id,v.version,v.root,v.parent,'full',0,costs.bytes,costs.size,v.rl,v.rh,
       packets.bytes,packets.size,cardinality(v.packets),false
FROM bench_snapshot.version v
CROSS JOIN LATERAL bench_packed._encode(phydb_evidence._pack(v.costs)) costs
CROSS JOIN LATERAL bench_packed._encode(bench_packed._pack_packets(v.packets),true) packets;
