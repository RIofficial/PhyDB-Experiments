ALTER TABLE phydb_evidence._objects ADD COLUMN packed_costs bytea;
ALTER TABLE phydb_evidence._objects ADD CHECK (
    packed_costs IS NULL OR tag = 'N' AND octet_length(packed_costs) BETWEEN 1 AND 480000
);

CREATE FUNCTION phydb_evidence._tree_bytes(raw bytea, a integer, b integer)
RETURNS bytea LANGUAGE plpgsql IMMUTABLE STRICT SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    mid integer := (a+b)/2;
BEGIN
    IF b-a=1 THEN
        RETURN substring(raw, a*1024+1, 1024);
    END IF;
    RETURN phydb_evidence._hash(CASE WHEN mid-a=1 THEN 'L' ELSE 'N' END,
               phydb_evidence._tree_bytes(raw,a,mid)) ||
           phydb_evidence._hash(CASE WHEN b-mid=1 THEN 'L' ELSE 'N' END,
               phydb_evidence._tree_bytes(raw,mid,b));
END
$$;

CREATE OR REPLACE FUNCTION phydb_evidence._read_tree(model_id uuid, tree_hash bytea, k integer, a integer, b integer)
RETURNS bytea LANGUAGE plpgsql STABLE SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    stored record;
    raw bytea;
BEGIN
    IF a=0 AND b=(k+127)/128 AND b>1 THEN
        SELECT o.tag,o.codec,o.raw_length,o.payload,o.packed_costs INTO stored
        FROM phydb_evidence._objects AS o WHERE o.id=model_id AND o.hash=tree_hash;
        IF FOUND AND stored.packed_costs IS NOT NULL THEN
            raw := CASE WHEN octet_length(stored.packed_costs)=8*k THEN stored.packed_costs
                        ELSE phydb_evidence._inflate(stored.packed_costs,8*k) END;
            IF stored.tag IS DISTINCT FROM 'N' OR stored.codec IS DISTINCT FROM 0 OR
               stored.raw_length IS DISTINCT FROM 64 OR octet_length(raw) IS DISTINCT FROM 8*k OR
               phydb_evidence._hash('N',stored.payload) IS DISTINCT FROM tree_hash OR
               phydb_evidence._tree_bytes(raw,0,b) IS DISTINCT FROM stored.payload THEN
                RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'packed costs do not authenticate to the requested root';
            END IF;
            RETURN raw;
        END IF;
    END IF;
    RETURN phydb_evidence._legacy_read_tree(model_id,tree_hash,k,a,b);
END
$$;

CREATE OR REPLACE FUNCTION phydb_evidence._costs(model_id uuid, cost_root bytea, k integer)
RETURNS bigint[] LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
    SELECT phydb_evidence._unpack(phydb_evidence._read_tree(model_id,cost_root,k,0,(k+127)/128))
$$;

CREATE FUNCTION phydb_evidence._store_costs(model_id uuid, costs bigint[], compressed boolean)
RETURNS bytea LANGUAGE plpgsql VOLATILE SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    n integer := cardinality(costs);
    leaves integer := (n+127)/128;
    raw bytea := phydb_evidence._pack(costs);
    node bytea;
    root bytea;
BEGIN
    IF leaves=1 THEN
        RETURN phydb_evidence._put(model_id,'L',raw,compressed);
    END IF;
    node := phydb_evidence._tree_bytes(raw,0,leaves);
    root := phydb_evidence._hash('N',node);
    IF EXISTS (SELECT 1 FROM phydb_evidence._objects AS o WHERE o.id=model_id AND o.hash=root) THEN
        IF phydb_evidence._read_tree(model_id,root,n,0,leaves) IS DISTINCT FROM raw THEN
            RAISE EXCEPTION USING ERRCODE = 'XX001', MESSAGE = 'colliding packed cost root';
        END IF;
    ELSE
        INSERT INTO phydb_evidence._objects (id,hash,tag,codec,raw_length,payload,packed_costs)
        VALUES (model_id,root,'N',0,64,node,
                CASE WHEN compressed THEN coalesce(phydb_evidence._deflate_packet(raw),raw) ELSE raw END);
    END IF;
    RETURN root;
END
$$;

REVOKE ALL ON FUNCTION phydb_evidence._tree_bytes(bytea,integer,integer),
    phydb_evidence._store_costs(uuid,bigint[],boolean),
    phydb_evidence._legacy_read_tree(uuid,bytea,integer,integer,integer) FROM PUBLIC;
