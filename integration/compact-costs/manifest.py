"""Set up the temporary benchmark schema for a co-located manifest."""
from pathlib import Path


def setup_manifest(conn, publish_oid):
    conn.execute((Path(__file__).parent / 'packed-manifest.sql').read_text(encoding='utf-8'),
                 prepare=False)
    function = conn.execute("SELECT pg_get_functiondef(%s::regprocedure)", (publish_oid,)).fetchone()[0]
    start = function.index("    new_root := phydb_evidence._put(model_id, 'V',")
    end = function.index('    UPDATE phydb_evidence._heads', start)
    revised = """    new_root := phydb_evidence._hash('V',phydb_evidence._manifest_bytes(
        version83,model.k,expected_head,model_hash,cost_hash,bundle_hash));
    INSERT INTO phydb_evidence._versions (id,version,root,model_hash,cost_hash,bundle_hash,parent83,labels83)
    VALUES (model_id,version83,new_root,model_hash,cost_hash,bundle_hash,expected_head,model.k);
"""
    conn.execute(function[:start] + revised + function[end:], prepare=False)
    for signature in ('result_at(uuid,bytea,integer)', 'audit(uuid,bytea,bigint,bytea)'):
        function = conn.execute("SELECT pg_get_functiondef(%s::regprocedure)",
                                ('phydb_evidence.' + signature,)).fetchone()[0]
        start = function.index('v.version, v.root, v.model_hash, v.cost_hash, v.bundle_hash, o.tag')
        end = function.index('WHERE v.id = model_id', start)
        into = ' INTO entry' if signature.startswith('result_at') else ''
        select = ('v.version, v.root, v.model_hash, v.cost_hash, v.bundle_hash, '
                  f'v.tag, v.codec, v.raw_length, v.payload{into} '
                  'FROM phydb_evidence._manifest_rows AS v ')
        conn.execute(function[:start] + select + function[end:], prepare=False)
