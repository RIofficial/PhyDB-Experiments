ALTER TABLE phydb_evidence._versions ALTER COLUMN model_hash DROP NOT NULL;
ALTER TABLE phydb_evidence._versions ADD CHECK (model_hash IS NOT NULL OR parent83 IS NOT NULL);

CREATE OR REPLACE VIEW phydb_evidence._manifest_rows AS
SELECT v.id, v.version, v.root, coalesce(v.model_hash, m.model_hash) AS model_hash,
       v.cost_hash, v.bundle_hash,
       CASE WHEN v.parent83 IS NOT NULL THEN 'V' ELSE o.tag END AS tag,
       CASE WHEN v.parent83 IS NOT NULL THEN 0::smallint ELSE o.codec END AS codec,
       CASE WHEN v.parent83 IS NOT NULL THEN 144 ELSE o.raw_length END AS raw_length,
       CASE WHEN v.parent83 IS NOT NULL THEN phydb_evidence._manifest_bytes(
           v.version, v.labels83, v.parent83, coalesce(v.model_hash,m.model_hash), v.cost_hash, v.bundle_hash)
           ELSE o.payload END AS payload
FROM phydb_evidence._versions AS v
LEFT JOIN phydb_evidence._models AS m ON v.model_hash IS NULL AND m.id=v.id
LEFT JOIN phydb_evidence._objects AS o ON v.parent83 IS NULL AND o.id=v.id AND o.hash=v.root;

CREATE OR REPLACE FUNCTION phydb_evidence._read_manifest(model_id uuid, trusted_root bytea)
RETURNS phydb_evidence._manifest LANGUAGE plpgsql STABLE SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    entry record;
    numbers bigint[];
BEGIN
    SELECT v.version,v.model_hash,v.cost_hash,v.bundle_hash,v.tag,v.codec,v.raw_length,v.payload
    INTO entry FROM phydb_evidence._manifest_rows AS v WHERE v.id=model_id AND v.root=trusted_root;
    IF NOT FOUND OR entry.tag IS DISTINCT FROM 'V' OR entry.codec IS DISTINCT FROM 0 OR
       entry.raw_length IS DISTINCT FROM 144 OR octet_length(entry.payload) IS DISTINCT FROM 144 OR
       phydb_evidence._hash('V',entry.payload) IS DISTINCT FROM trusted_root OR
       substring(entry.payload,49,96) IS DISTINCT FROM
           (entry.model_hash || entry.cost_hash || entry.bundle_hash) THEN
        RAISE EXCEPTION USING ERRCODE='XX001', MESSAGE='invalid or inconsistent format-83 manifest';
    END IF;
    numbers := phydb_evidence._unpack(substring(entry.payload,1,16));
    IF numbers[1] IS DISTINCT FROM entry.version OR numbers[2] NOT BETWEEN 1 AND 60000 THEN
        RAISE EXCEPTION USING ERRCODE='XX001', MESSAGE='invalid format-83 manifest version or label count';
    END IF;
    RETURN ROW(entry.version,numbers[2]::integer,substring(entry.payload,17,32),
               entry.model_hash,entry.cost_hash,entry.bundle_hash);
END
$$;
