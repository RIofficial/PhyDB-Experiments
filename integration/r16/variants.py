"""Independent changes to isolated 1.6 benchmark databases."""

NATIVE_PUT = """
CREATE OR REPLACE FUNCTION phydb_evidence._put(model_id uuid, object_tag text, raw bytea, compressed boolean)
RETURNS bytea AS '$libdir/phydb_evidence','phydb_r16_put'
LANGUAGE C VOLATILE PARALLEL UNSAFE SET search_path=pg_catalog,pg_temp
"""

NATIVE_GET = """
CREATE OR REPLACE FUNCTION phydb_evidence._get(model_id uuid, object_hash bytea, expected_tag text)
RETURNS bytea AS '$libdir/phydb_evidence','phydb_r16_get'
LANGUAGE C STABLE PARALLEL UNSAFE SET search_path=pg_catalog,pg_temp
"""

INLINE = """
ALTER TABLE phydb_evidence._objects SET (toast_tuple_target=4096);
ALTER TABLE phydb_evidence._objects ALTER COLUMN payload SET STORAGE MAIN
"""

CODEC = """
CREATE OR REPLACE FUNCTION phydb_evidence._deflate(bytea) RETURNS bytea
AS '$libdir/phydb_evidence','phydb_r16_encode' LANGUAGE C IMMUTABLE STRICT;
CREATE OR REPLACE FUNCTION phydb_evidence._deflate_packet(bytea) RETURNS bytea
AS '$libdir/phydb_evidence','phydb_r16_encode' LANGUAGE C IMMUTABLE STRICT
"""

PARTITION = """
DO $partition$
DECLARE
    names text[];
    definitions text[];
    relations regclass[];
BEGIN
    IF EXISTS (SELECT FROM phydb_evidence._objects) THEN
        RAISE EXCEPTION 'partition screening requires a fresh database';
    END IF;
    SELECT array_agg(conname ORDER BY oid), array_agg(pg_get_constraintdef(oid) ORDER BY oid),
           array_agg(conrelid::regclass ORDER BY oid)
        INTO names,definitions,relations
    FROM pg_constraint WHERE contype='f' AND confrelid='phydb_evidence._objects'::regclass;
    IF cardinality(names) IS DISTINCT FROM 4 THEN
        RAISE EXCEPTION 'unexpected object relations';
    END IF;
    ALTER TABLE phydb_evidence._objects RENAME TO _objects_template;
    CREATE TABLE phydb_evidence._objects (LIKE phydb_evidence._objects_template INCLUDING ALL) PARTITION BY HASH (id);
    ALTER TABLE phydb_evidence._objects ADD FOREIGN KEY (id) REFERENCES phydb_evidence._models(id);
    FOR part IN 0..7 LOOP
        EXECUTE format('CREATE TABLE phydb_evidence.%I PARTITION OF phydb_evidence._objects
                        FOR VALUES WITH (MODULUS 8, REMAINDER %s)', '_objects_p'||part,part);
    END LOOP;
    FOR i IN 1..cardinality(names) LOOP
        EXECUTE format('ALTER TABLE %s DROP CONSTRAINT %I', relations[i], names[i]);
        EXECUTE format('ALTER TABLE %s ADD CONSTRAINT %I %s', relations[i], names[i], definitions[i]);
    END LOOP;
    REVOKE ALL ON phydb_evidence._objects FROM PUBLIC;
END
$partition$
"""

BOUNDS = """
CREATE FUNCTION phydb_evidence._nested_native(bigint[],bigint[],bigint[],bigint[],integer)
RETURNS boolean AS '$libdir/phydb_evidence','phydb_r16_nested' LANGUAGE C IMMUTABLE STRICT;
REVOKE ALL ON FUNCTION phydb_evidence._nested_native(bigint[],bigint[],bigint[],bigint[],integer) FROM PUBLIC;
CREATE OR REPLACE FUNCTION phydb_evidence._nested(l bigint[], h bigint[], model phydb_evidence._model)
RETURNS boolean LANGUAGE sql IMMUTABLE SET search_path=pg_catalog,pg_temp AS $$
    SELECT coalesce(phydb_evidence._nested_native(l,h,($3).lo,($3).hi,($3).n),false)
$$
"""


VARIANTS = {
    'native_put': NATIVE_PUT,
    'native_get': NATIVE_GET,
    'inline': INLINE,
    'partition': PARTITION,
    'codec': CODEC,
    'bounds': BOUNDS,
}


def configure(conn, variant):
    for name in variant.split('+'):
        conn.execute(VARIANTS[name], prepare=False)