-- Opt-in read paths over the existing format-83 relations.
CREATE SCHEMA phydb_readopt;
REVOKE ALL ON SCHEMA phydb_readopt FROM PUBLIC;

CREATE FUNCTION phydb_readopt._costs(model_id uuid, cost_root bytea, k integer)
RETURNS bigint[] LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT phydb_evidence._unpack(phydb_evidence._read_tree(model_id,cost_root,k,0,(k+127)/128));
$$;

CREATE FUNCTION phydb_readopt._math_result(bigint[],bigint[],bigint[],bigint[],bigint[],bigint[],bigint[])
RETURNS bigint[] AS '$libdir/phydb','phydb_result' LANGUAGE C IMMUTABLE STRICT PARALLEL UNSAFE;

CREATE FUNCTION phydb_readopt._inspect(model_id uuid, manifest phydb_evidence._manifest,
                                      model phydb_evidence._model, query_index integer)
RETURNS bigint[] LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    raw bytea := phydb_evidence._get(model_id, manifest.bundle_hash, 'Q');
    count83 integer := phydb_evidence._bundle_count(raw, model.n);
    costs bigint[];
    anchor_hash bytea := substring(raw, 1, 32);
    anchor_raw bytea;
    anchor_cost_hash bytea;
    anchor_proof_hash bytea;
    anchor_costs bigint[];
    anchor_packet bigint[];
    anchor_header bigint[];
    entry_at integer;
    bounds bigint[];
    lo bigint[];
    hi bigint[];
    proof_hash bytea;
    packet bigint[];
    header bigint[];
    answer bigint[];
BEGIN
    IF manifest.k <> model.k THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'manifest and model label counts disagree';
    END IF;
    IF query_index IS NOT NULL AND query_index NOT BETWEEN 0 AND count83 - 1 THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'PhyDB query index is outside the bundle';
    END IF;
    costs := phydb_readopt._costs(model_id, manifest.cost_hash, model.k);
    IF anchor_hash <> phydb_evidence._zero() THEN
        anchor_raw := phydb_evidence._get(model_id, anchor_hash, 'A');
        IF substring(anchor_raw, 1, 32) IS DISTINCT FROM manifest.model_hash THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'detached anchor belongs to a different model';
        END IF;
        anchor_cost_hash := substring(anchor_raw, 33, 32);
        anchor_proof_hash := substring(anchor_raw, 65, 32);
        IF anchor_cost_hash = manifest.cost_hash THEN
            anchor_costs := costs;
        ELSE
            anchor_costs := phydb_readopt._costs(model_id, anchor_cost_hash, model.k);
        END IF;
        anchor_packet := phydb_evidence._unpack(phydb_evidence._get(model_id, anchor_proof_hash, 'P'));
        anchor_header := phydb_readopt._math_result(model.offsets, model.labels, anchor_costs, model.edges,
                                                model.lo, model.hi, anchor_packet);
        IF anchor_header[1] < 0 THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'detached anchor lacks a feasible global proof';
        END IF;
    END IF;
    FOR i IN 0..count83 - 1 LOOP
        entry_at := 41 + i * (16 * model.n + 32);
        bounds := phydb_evidence._unpack(substring(raw, entry_at, 16 * model.n));
        lo := bounds[1:model.n];
        hi := bounds[model.n + 1:2 * model.n];
        IF NOT phydb_evidence._nested(lo, hi, model) OR (i = 0 AND (lo <> model.lo OR hi <> model.hi)) THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'invalid bounds in format-83 bundle';
        END IF;
        proof_hash := substring(raw, entry_at + 16 * model.n, 32);
        IF proof_hash = anchor_proof_hash THEN
            packet := anchor_packet;
        ELSE
            packet := phydb_evidence._unpack(phydb_evidence._get(model_id, proof_hash, 'P'));
        END IF;
        IF packet[1] = 2 THEN
            IF packet IS DISTINCT FROM phydb_evidence._transfer(model.offsets, costs, anchor_costs, anchor_header, lo, hi) THEN
                RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'format-83 transfer proof disagrees with checked anchor';
            END IF;
            header := packet[2:model.n + 2];
        ELSIF proof_hash = anchor_proof_hash AND manifest.cost_hash = anchor_cost_hash
              AND lo = model.lo AND hi = model.hi THEN
            -- The anchor proved the identical model, costs, packet, and query box in this snapshot.
            header := anchor_header;
        ELSE
            header := phydb_readopt._math_result(model.offsets, model.labels, costs, model.edges, lo, hi, packet);
        END IF;
        IF i = 0 THEN
            IF header[1] = -1 AND anchor_hash <> phydb_evidence._zero() THEN
                RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'infeasible bundle has a detached anchor';
            ELSIF header[1] >= 0 AND packet[1] <> 2 AND
                  (anchor_cost_hash IS DISTINCT FROM manifest.cost_hash OR anchor_proof_hash IS DISTINCT FROM proof_hash) THEN
                RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'fresh global proof is missing its exact anchor binding';
            END IF;
        END IF;
        IF i = query_index THEN answer := header; END IF;
    END LOOP;
    RETURN answer;
END;
$$;

CREATE FUNCTION phydb_readopt.result_at(model_id uuid, trusted_root bytea, query_index integer)
RETURNS bigint[] LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    manifest phydb_evidence._manifest;
    model phydb_evidence._model;
    entry record;
BEGIN
    PERFORM phydb_evidence._require_owner(model_id);
    IF query_index IS NULL THEN RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'missing query index'; END IF;
    SELECT v.version, v.root, v.model_hash, v.cost_hash, v.bundle_hash, o.tag, o.codec, o.raw_length, o.payload
      INTO entry
      FROM phydb_evidence._versions AS v
      JOIN phydb_evidence._objects AS o ON o.id = v.id AND o.hash = v.root
      WHERE v.id = model_id AND v.root = trusted_root;
    IF NOT FOUND OR entry.tag IS DISTINCT FROM 'V' OR entry.codec IS DISTINCT FROM 0 OR
       entry.raw_length IS DISTINCT FROM 144 OR octet_length(entry.payload) IS DISTINCT FROM 144 OR
       phydb_evidence._hash('V', entry.payload) IS DISTINCT FROM trusted_root OR
       substring(entry.payload, 49, 96) IS DISTINCT FROM (entry.model_hash || entry.cost_hash || entry.bundle_hash) THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'missing or inconsistent format-83 manifest';
    END IF;
    model := phydb_evidence._read_model(model_id, entry.model_hash);
    IF substring(entry.payload, 1, 16) IS DISTINCT FROM phydb_evidence._pack(ARRAY[entry.version, model.k::bigint]) THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'format-83 manifest version or size disagrees';
    END IF;
    manifest := ROW(entry.version, model.k, substring(entry.payload,17,32), entry.model_hash,
                    entry.cost_hash, entry.bundle_hash);
    RETURN phydb_readopt._inspect(model_id, manifest, model, query_index);
END;
$$;

CREATE FUNCTION phydb_readopt.audit(model_id uuid, trusted_head bytea, trusted_earliest bigint,
                                    trusted_signer bytea DEFAULT NULL)
RETURNS bigint LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    current_head phydb_evidence._heads;
    checkpoint phydb_evidence._floor;
    model_hash83 bytea;
    model phydb_evidence._model;
    manifest phydb_evidence._manifest;
    entry record;
    cursor_hash bytea := trusted_head;
    cursor_version bigint;
    nversions bigint := 0;
    proof_key bytea;
    -- Lifetime is one call in one PostgreSQL statement snapshot. Cache only successful checks.
    checked bytea[] := ARRAY[]::bytea[];
BEGIN
    PERFORM phydb_evidence._require_owner(model_id);
    IF octet_length(trusted_head) IS DISTINCT FROM 32 OR trusted_earliest IS NULL OR trusted_earliest < 0 OR
       (trusted_signer IS NOT NULL AND octet_length(trusted_signer) <> 32) THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'invalid PhyDB external trust pins';
    END IF;
    SELECT h.* INTO STRICT current_head FROM phydb_evidence._heads AS h WHERE h.id = model_id;
    IF current_head.root IS DISTINCT FROM trusted_head OR current_head.version IS NULL THEN
        RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'PhyDB external head does not match the snapshot';
    END IF;
    IF trusted_earliest > current_head.version THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'PhyDB catalog or external earliest version mismatch';
    END IF;
    SELECT f.* INTO checkpoint FROM phydb_evidence._floor AS f WHERE f.id = model_id;
    IF FOUND THEN
        IF checkpoint.signer IS DISTINCT FROM trusted_signer THEN
            RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'PhyDB checkpoint signer does not match the external key';
        END IF;
        IF checkpoint.earliest IS DISTINCT FROM trusted_earliest OR checkpoint.version > current_head.version OR
           checkpoint.version < trusted_earliest OR checkpoint.version - trusted_earliest >= checkpoint.requested_window OR
           phydb_evidence._ed25519_verify(phydb_evidence._checkpoint_message(checkpoint.version, checkpoint.root,
                    checkpoint.requested_window), trusted_signer, checkpoint.signature) IS DISTINCT FROM true THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'PhyDB checkpoint signature or retained floor is invalid';
        END IF;
    ELSIF trusted_earliest <> 0 THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'PhyDB truncated history lacks a signed checkpoint';
    END IF;
    SELECT m.model_hash INTO STRICT model_hash83 FROM phydb_evidence._models AS m WHERE m.id = model_id;
    model := phydb_evidence._read_model(model_id, model_hash83);
    cursor_version := current_head.version;

    FOR entry IN
        SELECT v.version, v.root, v.model_hash, v.cost_hash, v.bundle_hash, o.tag, o.codec, o.raw_length, o.payload
        FROM phydb_evidence._versions AS v
        LEFT JOIN phydb_evidence._objects AS o ON o.id = v.id AND o.hash = v.root
        WHERE v.id = model_id ORDER BY v.version DESC
    LOOP
        IF entry.version <> cursor_version OR cursor_version < trusted_earliest OR entry.root IS DISTINCT FROM cursor_hash OR
           entry.model_hash IS DISTINCT FROM model_hash83 OR
           (cursor_version = checkpoint.version AND cursor_hash IS DISTINCT FROM checkpoint.root) OR
           entry.tag IS DISTINCT FROM 'V' OR entry.codec IS DISTINCT FROM 0 OR
           entry.raw_length IS DISTINCT FROM 144 OR octet_length(entry.payload) IS DISTINCT FROM 144 OR
           phydb_evidence._hash('V', entry.payload) IS DISTINCT FROM cursor_hash OR
           substring(entry.payload, 1, 16) IS DISTINCT FROM phydb_evidence._pack(ARRAY[cursor_version, model.k::bigint]) OR
           substring(entry.payload, 49, 96) IS DISTINCT FROM (model_hash83 || entry.cost_hash || entry.bundle_hash) THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'PhyDB manifest, catalog, or chain disagrees';
        END IF;
        proof_key := entry.cost_hash || entry.bundle_hash;
        IF NOT (proof_key = ANY(checked)) THEN
            manifest := ROW(cursor_version, model.k, substring(entry.payload, 17, 32), model_hash83,
                            entry.cost_hash, entry.bundle_hash);
            PERFORM phydb_readopt._inspect(model_id, manifest, model, NULL);
            IF cardinality(checked) < 256 THEN checked := array_append(checked, proof_key); END IF;
        END IF;
        cursor_hash := substring(entry.payload, 17, 32);
        cursor_version := cursor_version - 1;
        nversions := nversions + 1;
    END LOOP;
    IF cursor_version <> trusted_earliest - 1 OR (trusted_earliest = 0 AND cursor_hash <> phydb_evidence._zero()) THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'PhyDB retained range or genesis disagrees';
    END IF;
    RETURN nversions;
END;
$$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA phydb_readopt FROM PUBLIC;
