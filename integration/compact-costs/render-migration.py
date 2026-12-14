"""Render the tested prototype as an extension upgrade and preserve its canonical export."""
from pathlib import Path

from screen import setup

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / 'postgresql/evidence'
HERE = Path(__file__).resolve().parent


def definition(sql, routine):
    marker = 'FUNCTION phydb_evidence.' + routine + '('
    start = sql.rindex('CREATE ', 0, sql.index(marker))
    end = sql.index('$$;', start) + 3
    return sql[start:end]


class Row:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return (self.value,)


class RecordingConnection:
    def __init__(self, release):
        self.sql = []
        self.publish = definition(release, 'publish')
        self.release = release

    def execute(self, command, parameters=None, *, prepare=None):
        if 'SELECT pg_get_functiondef' in command:
            routine = parameters[0].split('(')[0].split('.')[-1] if parameters else 'publish'
            return Row(self.publish if routine == 'publish' else definition(self.release, routine))
        if command.startswith("ALTER EXTENSION"):
            return
        if command.startswith('CREATE OR REPLACE FUNCTION phydb_evidence.publish('):
            self.publish = command
            return
        self.sql.append(command)


def render():
    initial = (EVIDENCE / 'phydb_evidence--1.0.sql').read_text(encoding='utf-8')
    signed = (EVIDENCE / 'phydb_evidence--1.0--1.1.sql').read_text(encoding='utf-8')
    release = (EVIDENCE / 'phydb_evidence--1.2--1.6.sql').read_text(encoding='utf-8')
    conn = RecordingConnection(release)
    setup(conn, ROOT, 'compact_final')

    for index, body in enumerate(conn.sql):
        if not body.startswith('CREATE OR REPLACE FUNCTION phydb_evidence.result_at('):
            continue
        body = body.replace('    entry record;', '    entry record;\n    numbers bigint[];\n    answer bigint[];')
        start = body.index('    model := phydb_evidence._read_model(model_id, entry.model_hash);')
        stop = body.index('END;\n$$;', start)
        conn.sql[index] = body[:start] + """    numbers := phydb_evidence._unpack(substring(entry.payload,1,16));
    IF numbers[1] IS DISTINCT FROM entry.version OR numbers[2] NOT BETWEEN 1 AND 60000 THEN
        RAISE EXCEPTION USING ERRCODE='XX001', MESSAGE='invalid format-83 manifest version or label count';
    END IF;
    manifest := ROW(entry.version,numbers[2]::integer,substring(entry.payload,17,32),
                    entry.model_hash,entry.cost_hash,entry.bundle_hash);
    answer := phydb_evidence._cached_result(model_id,manifest.model_hash,manifest.cost_hash,
        manifest.bundle_hash,manifest.k,query_index);
    IF answer IS NOT NULL THEN RETURN answer; END IF;
    model := phydb_evidence._read_model(model_id,manifest.model_hash);
    answer := phydb_evidence._inspect_checked(model_id,manifest,model,query_index,true);
    PERFORM phydb_evidence._remember_result(model_id,manifest.model_hash,manifest.cost_hash,
        manifest.bundle_hash,manifest.k,query_index,
        phydb_evidence._cache_dependencies(model_id,manifest,model),answer);
    RETURN answer;
""" + body[stop:]
        conn.sql.insert(index, (HERE / 'cache.sql').read_text(encoding='utf-8'))
        break
    else:
        raise ValueError('missing candidate result function')

    cost_proof = definition(initial, 'cost_proof')
    cost_proof = cost_proof.replace("    path bytea", "    cost_raw bytea;\n    path bytea")
    cost_proof = cost_proof.replace(
        "    leaf_index := flat_index / 128;",
        "    cost_raw := phydb_evidence._read_tree(model_id,manifest.cost_hash,manifest.k,0,b);\n"
        "    leaf_index := flat_index / 128;")
    cost_proof = cost_proof.replace("    cursor_hash bytea;\n", "").replace("    cursor_hash := manifest.cost_hash;\n", "")
    cost_proof = cost_proof.replace("        raw := phydb_evidence._get(model_id, cursor_hash, 'N');",
                                    "        raw := phydb_evidence._tree_bytes(cost_raw,a,b);")
    cost_proof = cost_proof.replace("            cursor_hash := substring(raw, 1, 32);\n", "")
    cost_proof = cost_proof.replace("            cursor_hash := substring(raw, 33, 32);\n", "")
    cost_proof = cost_proof.replace("    raw := phydb_evidence._get(model_id, cursor_hash, 'L');",
                                    "    raw := phydb_evidence._tree_bytes(cost_raw,a,b);")
    gc_children = definition(signed, '_gc_children')
    gc_children = gc_children.replace('    tag83 text;', '    tag83 text;\n    packed_costs bytea;\n    packed_k integer;')
    gc_children = gc_children.replace(
        '    SELECT o.tag INTO tag83 FROM phydb_evidence._objects AS o WHERE o.id = model_id AND o.hash = object_hash;'
        "\n    IF NOT FOUND THEN",
        """    IF EXISTS (SELECT 1 FROM phydb_evidence._versions AS v
               WHERE v.id=model_id AND v.root=object_hash AND v.parent83 IS NOT NULL) THEN
        tag83 := 'V';
    ELSE
        SELECT o.tag,o.packed_costs INTO tag83,packed_costs
        FROM phydb_evidence._objects AS o WHERE o.id=model_id AND o.hash=object_hash;
    END IF;
    IF tag83 IS NULL THEN""")
    gc_children = gc_children.replace("    raw := phydb_evidence._get(model_id, object_hash, tag83);",
        """    IF tag83='N' AND packed_costs IS NOT NULL THEN
        SELECT (phydb_evidence._unpack(substring(
            phydb_evidence._get(model_id,m.model_hash,'M'),9,8)))[1]::integer
        INTO STRICT packed_k FROM phydb_evidence._models AS m WHERE m.id=model_id;
        PERFORM phydb_evidence._read_tree(model_id,object_hash,packed_k,0,(packed_k+127)/128);
        RETURN;
    END IF;
    raw := phydb_evidence._get(model_id, object_hash, tag83);""")
    prune = definition(signed, 'prune')
    prune = prune.replace('    retain_from bigint;', '    retain_from bigint;\n    prior_objects bigint;')
    prune = prune.replace('    DELETE FROM phydb_evidence._versions AS v',
                          '    SELECT count(*) INTO prior_objects FROM phydb_evidence._snapshot_objects(model_id);\n'
                          '    DELETE FROM phydb_evidence._versions AS v')
    prune = prune.replace('    GET DIAGNOSTICS removed_objects = ROW_COUNT;',
                          '    SELECT prior_objects-count(*) INTO removed_objects FROM phydb_evidence._snapshot_objects(model_id);')
    rebuilt = (cost_proof, gc_children, prune)
    # Match the installed argument names of functions being replaced.
    fragment = [r"\echo Use ""ALTER EXTENSION phydb_evidence UPDATE TO '1.8'"" to load this file. \quit",
                'SET LOCAL search_path = pg_catalog, pg_temp;', *conn.sql, conn.publish,
                (HERE / 'snapshot-objects.sql').read_text(encoding='utf-8'),
                *(body.replace('CREATE FUNCTION ', 'CREATE OR REPLACE FUNCTION ', 1) for body in rebuilt),
                r"""
DO $privileges$
DECLARE
    entry record;
BEGIN
    FOR entry IN
        SELECT p.oid::regprocedure AS routine, acl.grantee
        FROM pg_proc AS p JOIN pg_namespace AS ns ON ns.oid=p.pronamespace
        CROSS JOIN LATERAL aclexplode(p.proacl) AS acl
        WHERE ns.nspname='phydb_evidence'
          AND p.proname IN ('_tree_bytes','_cost_frame','_unframe_cost','_legacy_read_tree','_store_costs',
              '_manifest_bytes','_legacy_object','_check_version_binding','_immutable_version_key','_snapshot_objects',
              '_cached_result','_remember_result','_cache_dependencies')
          AND acl.grantee<>p.proowner
    LOOP
        EXECUTE format('REVOKE ALL ON FUNCTION %s FROM %s',entry.routine,
            CASE WHEN entry.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(entry.grantee)) END);
    END LOOP;
    FOR entry IN
        SELECT r.oid::regclass AS relation, acl.grantee
        FROM pg_class AS r JOIN pg_namespace AS ns ON ns.oid=r.relnamespace
        CROSS JOIN LATERAL aclexplode(r.relacl) AS acl
        WHERE ns.nspname='phydb_evidence' AND r.relname='_manifest_rows' AND acl.grantee<>r.relowner
    LOOP
        EXECUTE format('REVOKE ALL ON TABLE %s FROM %s',entry.relation,
            CASE WHEN entry.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(entry.grantee)) END);
    END LOOP;
END
$privileges$;
"""]
    return '\n\n'.join(sql.rstrip('; \n') + (';' if not sql.startswith(r'\echo') else '') for sql in fragment) + '\n'


if __name__ == '__main__':
    print(render(), end='')
