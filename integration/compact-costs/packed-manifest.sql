ALTER TABLE phydb_evidence._versions
    ADD COLUMN parent83 bytea,
    ADD COLUMN labels83 integer,
    ADD CHECK (parent83 IS NULL AND labels83 IS NULL OR
               parent83 IS NOT NULL AND labels83 IS NOT NULL AND
               octet_length(parent83)=32 AND labels83 BETWEEN 1 AND 60000);

-- Referenced by HEAD and the signed floor through the existing version keys.
-- New manifests are backed by this same row, and legacy V objects remain readable.
ALTER TABLE phydb_evidence._versions DROP CONSTRAINT _versions_id_root_fkey;

CREATE FUNCTION phydb_evidence._manifest_bytes(
    version83 bigint, labels83 integer, parent83 bytea, model83 bytea, cost83 bytea, bundle83 bytea
) RETURNS bytea LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog,pg_temp AS $$
    SELECT phydb_evidence._pack(ARRAY[version83, labels83::bigint]) || parent83 || model83 || cost83 || bundle83
$$;

CREATE VIEW phydb_evidence._manifest_rows AS
SELECT v.id, v.version, v.root, v.model_hash, v.cost_hash, v.bundle_hash,
       CASE WHEN v.parent83 IS NOT NULL THEN 'V' ELSE o.tag END AS tag,
       CASE WHEN v.parent83 IS NOT NULL THEN 0::smallint ELSE o.codec END AS codec,
       CASE WHEN v.parent83 IS NOT NULL THEN 144 ELSE o.raw_length END AS raw_length,
       CASE WHEN v.parent83 IS NOT NULL THEN phydb_evidence._manifest_bytes(
           v.version, v.labels83, v.parent83, v.model_hash, v.cost_hash, v.bundle_hash)
           ELSE o.payload END AS payload
FROM phydb_evidence._versions AS v
LEFT JOIN phydb_evidence._objects AS o
    ON v.parent83 IS NULL AND o.id=v.id AND o.hash=v.root;

CREATE FUNCTION phydb_evidence._legacy_object(model_id uuid, object_hash bytea, expected_tag text)
RETURNS bytea AS '$libdir/phydb_evidence','phydb_r16_get'
LANGUAGE C STABLE PARALLEL UNSAFE SET search_path=pg_catalog,pg_temp;

CREATE OR REPLACE FUNCTION phydb_evidence._get(model_id uuid, object_hash bytea, expected_tag text)
RETURNS bytea LANGUAGE plpgsql STABLE SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    raw bytea;
BEGIN
    IF expected_tag='V' THEN
        SELECT v.payload INTO raw FROM phydb_evidence._manifest_rows AS v
        WHERE v.id=model_id AND v.root=object_hash AND v.tag='V' AND v.codec=0
          AND v.raw_length=144 AND octet_length(v.payload)=144;
        IF NOT FOUND OR phydb_evidence._hash('V',raw) IS DISTINCT FROM object_hash THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'missing or inconsistent packed format-83 manifest';
        END IF;
        RETURN raw;
    END IF;
    RETURN phydb_evidence._legacy_object(model_id,object_hash,expected_tag);
END
$$;

REVOKE ALL ON FUNCTION phydb_evidence._manifest_bytes(bigint,integer,bytea,bytea,bytea,bytea),
    phydb_evidence._legacy_object(uuid,bytea,text) FROM PUBLIC;
REVOKE ALL ON phydb_evidence._manifest_rows FROM PUBLIC;
