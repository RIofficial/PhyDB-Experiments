"""Extend the proof cache to every result already checked in a bundle."""
from pathlib import Path

sql = (Path(__file__).resolve().parents[2] / 'postgresql/evidence/phydb_evidence--1.8--1.9.sql')
source = sql.read_text(encoding='utf-8')
start = source.index('CREATE FUNCTION phydb_evidence._inspect_and_cache(')
end = source.index('$$;', start) + 3
body = source[start:end].replace('CREATE FUNCTION', 'CREATE OR REPLACE FUNCTION', 1)
body = body.replace('    unique_objects bytea[];', '''    unique_objects bytea[];
    store_bundle boolean := count83 * ((model.n+1)*8+8)+64 <= 16384;
    checked_results bytea[] := ARRAY[]::bytea[];''')
body = body.replace('        IF i = query_index THEN answer := header; END IF;',
'''        IF i = query_index THEN answer := header; END IF;
        IF store_bundle THEN
            checked_results := array_append(checked_results, phydb_evidence._pack(header));
        END IF;''')
body = body.replace('''        PERFORM phydb_evidence._remember_result(model_id,manifest.model_hash,manifest.cost_hash,
            manifest.bundle_hash,manifest.k,query_index,unique_objects,answer);''',
'''        IF store_bundle THEN
            PERFORM phydb_evidence._remember_bundle(model_id,manifest.model_hash,manifest.cost_hash,
                manifest.bundle_hash,manifest.k,query_index,unique_objects,checked_results);
        ELSE
            PERFORM phydb_evidence._remember_result(model_id,manifest.model_hash,manifest.cost_hash,
                manifest.bundle_hash,manifest.k,query_index,unique_objects,answer);
        END IF;''')

print(r"""\echo Use ALTER EXTENSION phydb_evidence UPDATE TO '1.10' to load this file. \quit
SET LOCAL search_path=pg_catalog,pg_temp;

CREATE FUNCTION phydb_evidence._remember_bundle(uuid,bytea,bytea,bytea,integer,integer,bytea[],bytea[])
RETURNS void AS '$libdir/phydb_evidence','phydb_compact_remember_bundle'
LANGUAGE C STABLE STRICT PARALLEL UNSAFE SET search_path=pg_catalog,pg_temp;

DO $privileges$
DECLARE
    entry record;
BEGIN
    FOR entry IN
        SELECT p.oid::regprocedure AS routine, acl.grantee
        FROM pg_proc AS p JOIN pg_namespace AS ns ON ns.oid=p.pronamespace
        CROSS JOIN LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) AS acl
        WHERE ns.nspname='phydb_evidence' AND p.proname='_remember_bundle' AND acl.grantee<>p.proowner
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM %s',entry.routine,
            CASE WHEN entry.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(entry.grantee)) END);
    END LOOP;
END
$privileges$;
""")
print(body)
