CREATE FUNCTION phydb_evidence._snapshot_objects(model_id uuid)
RETURNS TABLE(hash bytea, tag text, codec smallint, raw_length integer, payload bytea)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    WITH RECURSIVE model_size AS (
        SELECT (phydb_evidence._unpack(substring(
            phydb_evidence._get(model_id,m.model_hash,'M'),9,8)))[1]::integer AS k
        FROM phydb_evidence._models AS m WHERE m.id=model_id
    ), segments(raw,a,b,root_segment) AS (
        SELECT phydb_evidence._read_tree(model_id,o.hash,m.k,0,(m.k+127)/128),
               0,(m.k+127)/128,true
        FROM phydb_evidence._objects AS o CROSS JOIN model_size AS m
        WHERE o.id=model_id AND o.packed_costs IS NOT NULL
        UNION ALL
        SELECT s.raw,c.a,c.b,false FROM segments AS s
        CROSS JOIN LATERAL (VALUES (s.a,(s.a+s.b)/2),((s.a+s.b)/2,s.b)) AS c(a,b)
        WHERE s.b-s.a>1
    ), virtual_costs AS (
        SELECT CASE WHEN b-a=1 THEN 'L' ELSE 'N' END AS tag,
               phydb_evidence._tree_bytes(raw,a,b) AS payload
        FROM segments WHERE NOT root_segment
    ), objects AS (
        SELECT o.hash,o.tag,o.codec,o.raw_length,o.payload,0 AS priority
        FROM phydb_evidence._objects AS o WHERE o.id=model_id
        UNION ALL
        SELECT v.root,v.tag,v.codec,v.raw_length,v.payload,1
        FROM phydb_evidence._manifest_rows AS v
        JOIN phydb_evidence._versions AS p ON p.id=v.id AND p.version=v.version
        WHERE v.id=model_id AND p.parent83 IS NOT NULL
        UNION ALL
        SELECT phydb_evidence._hash(c.tag,c.payload),c.tag,0::smallint,octet_length(c.payload),c.payload,2
        FROM virtual_costs AS c
    )
    SELECT DISTINCT ON (o.hash) o.hash,o.tag,o.codec,o.raw_length,o.payload
    FROM objects AS o ORDER BY o.hash,o.priority
$$;

REVOKE ALL ON FUNCTION phydb_evidence._snapshot_objects(uuid) FROM PUBLIC;
