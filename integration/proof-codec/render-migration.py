"""Generate the physical proof codec and authenticated-read upgrade."""
from pathlib import Path

root = Path(__file__).resolve().parents[2]
evidence = root / 'postgresql/evidence'


def function(sql, name):
    mark = 'FUNCTION phydb_evidence.' + name + '('
    start = sql.rindex('CREATE ', 0, sql.index(mark))
    return sql[start:sql.index('$$;', start) + 3]


prior = (evidence / 'phydb_evidence--1.7--1.8.sql').read_text(encoding='utf-8')
original = (evidence / 'phydb_evidence--1.2--1.6.sql').read_text(encoding='utf-8')

intro = r"""\echo Use ALTER EXTENSION phydb_evidence UPDATE TO '1.9' to load this file. \quit
SET LOCAL search_path=pg_catalog,pg_temp;

DO $constraints$
DECLARE
    name83 name;
BEGIN
    SELECT conname INTO STRICT name83 FROM pg_constraint
    WHERE conrelid='phydb_evidence._objects'::regclass AND contype='c'
      AND pg_get_constraintdef(oid) LIKE '%codec%';
    EXECUTE format('ALTER TABLE phydb_evidence._objects DROP CONSTRAINT %I',name83);
END
$constraints$;

ALTER TABLE phydb_evidence._objects ADD CONSTRAINT _objects_codec_check CHECK (
    codec=0 AND octet_length(payload)=raw_length OR
    codec=1 AND tag IN ('L','P','Q') AND octet_length(payload) BETWEEN 1 AND raw_length-1 OR
    codec=2 AND tag='P' AND octet_length(payload) BETWEEN 5 AND raw_length-1
);

CREATE OR REPLACE FUNCTION phydb_evidence._put(model_id uuid, object_tag text, raw bytea, compressed boolean)
RETURNS bytea AS '$libdir/phydb_evidence','phydb_put_packed_proof'
LANGUAGE C VOLATILE PARALLEL UNSAFE SET search_path=pg_catalog,pg_temp;

CREATE FUNCTION phydb_evidence._decode_packed_proof(bytea,integer) RETURNS bytea
AS '$libdir/phydb_evidence','phydb_decode_packed_proof' LANGUAGE C IMMUTABLE STRICT;
"""

export = function(prior,'_snapshot_objects').replace('CREATE FUNCTION','CREATE OR REPLACE FUNCTION',1)
export = export.replace(
    'SELECT o.hash,o.tag,o.codec,o.raw_length,o.payload,0 AS priority',
    '''SELECT o.hash,o.tag,CASE WHEN o.codec=2 THEN 0::smallint ELSE o.codec END AS codec,o.raw_length,
               CASE WHEN o.codec=2 THEN phydb_evidence._decode_packed_proof(o.payload,o.raw_length)
                    ELSE o.payload END AS payload,0 AS priority''')

inspect = function(original,'_inspect_checked').replace('CREATE FUNCTION phydb_evidence._inspect_checked',
                                                        'CREATE FUNCTION phydb_evidence._inspect_and_cache')
inspect = inspect.replace('    answer bigint[];', '''    answer bigint[];
    costs_used bytea[] := ARRAY[manifest.cost_hash];
    objects_used bytea[] := ARRAY[manifest.model_hash,manifest.bundle_hash];
    unique_objects bytea[];''')
inspect = inspect.replace("        anchor_proof_hash := substring(anchor_raw, 65, 32);",
    '''        anchor_proof_hash := substring(anchor_raw, 65, 32);
        costs_used := array_append(costs_used,anchor_cost_hash);
        objects_used := objects_used || ARRAY[anchor_hash,anchor_proof_hash];''')
inspect = inspect.replace('        proof_hash := substring(raw, entry_at + 16 * model.n, 32);',
    '''        proof_hash := substring(raw, entry_at + 16 * model.n, 32);
        objects_used := array_append(objects_used,proof_hash);''')
inspect = inspect.replace('    RETURN answer;',
    '''    -- Old cost trees can have separate leaf rows and use full verification on every read.
    IF model.k <= 128 OR NOT EXISTS (
        SELECT FROM unnest(costs_used) AS wanted(hash) WHERE NOT EXISTS (
            SELECT FROM phydb_evidence._objects AS o
            WHERE o.id=model_id AND o.hash=wanted.hash AND o.tag='N' AND o.packed_costs IS NOT NULL
        )
    ) THEN
        SELECT array_agg(DISTINCT hash) INTO unique_objects
        FROM unnest(objects_used || costs_used) AS deps(hash);
        PERFORM phydb_evidence._remember_result(model_id,manifest.model_hash,manifest.cost_hash,
            manifest.bundle_hash,manifest.k,query_index,unique_objects,answer);
    END IF;
    RETURN answer;''')

reader = function(prior,'result_at')
start = reader.index('    PERFORM phydb_evidence._require_owner(model_id);')
stop = reader.index("    IF NOT FOUND OR entry.tag", start)
reader = reader[:start] + '''    IF query_index IS NULL THEN
        PERFORM phydb_evidence._require_owner(model_id);
        RAISE EXCEPTION USING ERRCODE='22023', MESSAGE='missing query index';
    END IF;
    SELECT v.version, v.model_hash, v.cost_hash, v.bundle_hash, v.tag, v.codec, v.raw_length, v.payload
      INTO entry
      FROM phydb_evidence._manifest_rows AS v
      JOIN phydb_evidence._models AS m ON m.id=v.id
      WHERE v.id=model_id AND v.root=trusted_root AND m.owner_oid=session_user::regrole::oid;
    IF NOT FOUND THEN
        PERFORM phydb_evidence._require_owner(model_id);
        RAISE EXCEPTION USING ERRCODE='XX001', MESSAGE='missing or inconsistent format-83 manifest';
    END IF;
''' + reader[stop:].replace('IF NOT FOUND OR entry.tag', 'IF entry.tag', 1)
start = reader.index('    answer := phydb_evidence._inspect_checked')
reader = reader[:start] + '''    RETURN phydb_evidence._inspect_and_cache(model_id,manifest,model,query_index,true);
END;
$$;'''

acl = """
DROP FUNCTION phydb_evidence._cache_dependencies(uuid,phydb_evidence._manifest,phydb_evidence._model);

DO $privileges$
DECLARE
    entry record;
BEGIN
    FOR entry IN
        SELECT p.oid::regprocedure AS routine, acl.grantee
        FROM pg_proc AS p JOIN pg_namespace AS ns ON ns.oid=p.pronamespace
        CROSS JOIN LATERAL aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) AS acl
        WHERE ns.nspname='phydb_evidence'
          AND p.proname IN ('_decode_packed_proof','_inspect_and_cache')
          AND acl.grantee<>p.proowner
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM %s',entry.routine,
            CASE WHEN entry.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(entry.grantee)) END);
    END LOOP;
END
$privileges$;
"""

print('\n\n'.join((intro.strip(),export,inspect,reader,acl.strip())))
