CREATE FUNCTION phydb_evidence._cached_result(uuid,bytea,bytea,bytea,integer,integer)
RETURNS bigint[] AS '$libdir/phydb_evidence','phydb_compact_cached_result'
LANGUAGE C STABLE STRICT PARALLEL UNSAFE SET search_path=pg_catalog,pg_temp;

CREATE FUNCTION phydb_evidence._remember_result(uuid,bytea,bytea,bytea,integer,integer,bytea[],bigint[])
RETURNS void AS '$libdir/phydb_evidence','phydb_compact_remember_result'
LANGUAGE C STABLE STRICT PARALLEL UNSAFE SET search_path=pg_catalog,pg_temp;

CREATE FUNCTION phydb_evidence._cache_dependencies(
    model_id uuid, manifest phydb_evidence._manifest, model phydb_evidence._model
) RETURNS bytea[] LANGUAGE plpgsql STABLE SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    bundle bytea := phydb_evidence._get(model_id,manifest.bundle_hash,'Q');
    count83 integer := phydb_evidence._bundle_count(bundle,model.n);
    anchor_hash bytea := substring(bundle,1,32);
    anchor bytea;
    cost_hashes bytea[] := ARRAY[manifest.cost_hash];
    hashes bytea[] := ARRAY[manifest.model_hash,manifest.bundle_hash];
    proofs bytea[];
BEGIN
    IF anchor_hash<>phydb_evidence._zero() THEN
        anchor := phydb_evidence._get(model_id,anchor_hash,'A');
        cost_hashes := array_append(cost_hashes,substring(anchor,33,32));
        hashes := hashes || ARRAY[anchor_hash,substring(anchor,65,32)];
    END IF;
    IF model.k>128 AND EXISTS (
        SELECT 1 FROM unnest(cost_hashes) AS wanted(hash)
        WHERE NOT EXISTS (
            SELECT 1 FROM phydb_evidence._objects AS o
            WHERE o.id=model_id AND o.hash=wanted.hash AND o.tag='N' AND o.packed_costs IS NOT NULL
        )
    ) THEN
        -- Legacy trees can span many independent rows. Keep their regular verification path.
        RETURN NULL;
    END IF;
    SELECT array_agg(substring(bundle,41+i*(16*model.n+32)+16*model.n,32))
    INTO proofs FROM generate_series(0,count83-1) AS entries(i);
    RETURN (SELECT array_agg(DISTINCT hash) FROM unnest(hashes || cost_hashes || proofs) AS all_objects(hash));
END
$$;

REVOKE ALL ON FUNCTION phydb_evidence._cached_result(uuid,bytea,bytea,bytea,integer,integer),
    phydb_evidence._remember_result(uuid,bytea,bytea,bytea,integer,integer,bytea[],bigint[]),
    phydb_evidence._cache_dependencies(uuid,phydb_evidence._manifest,phydb_evidence._model) FROM PUBLIC;
