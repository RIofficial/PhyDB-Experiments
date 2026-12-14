-- Optional R11 cost-tree reader. All nodes are authenticated in the same statement.
CREATE OR REPLACE FUNCTION phydb_readopt._costs(model_id uuid, cost_root bytea, k integer)
RETURNS bigint[] LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    leaves integer := (k + 127) / 128;
    bytes bytea;
    node_count integer;
    valid boolean;
BEGIN
    WITH RECURSIVE nodes(a,b,hash,tag,raw_length,raw) AS (
        SELECT 0, leaves, cost_root, o.tag, o.raw_length,
               CASE o.codec WHEN 0 THEN o.payload WHEN 1 THEN phydb_evidence._inflate(o.payload,o.raw_length) END
        FROM (VALUES (1)) AS seed(dummy)
        LEFT JOIN phydb_evidence._objects AS o ON o.id = model_id AND o.hash = cost_root
        UNION ALL
        SELECT child.a, child.b, child.hash, o.tag, o.raw_length,
               CASE o.codec WHEN 0 THEN o.payload WHEN 1 THEN phydb_evidence._inflate(o.payload,o.raw_length) END
        FROM nodes AS n
        CROSS JOIN LATERAL (VALUES
            (n.a,(n.a+n.b)/2,substring(n.raw,1,32)),
            ((n.a+n.b)/2,n.b,substring(n.raw,33,32))
        ) AS child(a,b,hash)
        LEFT JOIN phydb_evidence._objects AS o ON o.id = model_id AND o.hash = child.hash
        WHERE n.b - n.a > 1 AND n.tag = 'N' AND octet_length(n.raw) = 64
    )
    SELECT count(*), bool_and((
               tag = CASE WHEN b-a=1 THEN 'L' ELSE 'N' END
               AND octet_length(raw) = raw_length
               AND raw_length = CASE WHEN b-a=1 THEN 8*least(128,k-a*128) ELSE 64 END
               AND phydb_evidence._hash(tag,raw) = hash
           ) IS TRUE),
           string_agg(raw, ''::bytea ORDER BY a) FILTER (WHERE b-a=1)
    INTO node_count,valid,bytes
    FROM nodes;
    IF node_count <> 2*leaves-1 OR valid IS DISTINCT FROM true OR octet_length(bytes) IS DISTINCT FROM 8*k THEN
        RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'invalid authenticated cost tree';
    END IF;
    RETURN phydb_evidence._unpack(bytes);
END;
$$;

REVOKE ALL ON FUNCTION phydb_readopt._costs(uuid,bytea,integer) FROM PUBLIC;