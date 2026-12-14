ALTER TABLE phydb_evidence._heads DROP CONSTRAINT _heads_id_version_root_fkey;
ALTER TABLE phydb_evidence._floor DROP CONSTRAINT _floor_id_version_root_fkey;
ALTER TABLE phydb_evidence._versions DROP CONSTRAINT _versions_id_version_root_key;
ALTER TABLE phydb_evidence._heads ADD FOREIGN KEY (id,root) REFERENCES phydb_evidence._versions (id,root);
ALTER TABLE phydb_evidence._floor ADD FOREIGN KEY (id,root) REFERENCES phydb_evidence._versions (id,root);

CREATE FUNCTION phydb_evidence._check_version_binding() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF NEW.root IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM phydb_evidence._versions AS v
        WHERE v.id=NEW.id AND v.root=NEW.root AND v.version=NEW.version
    ) THEN
        RAISE EXCEPTION USING ERRCODE = '23503', MESSAGE = 'version and root do not bind the same PhyDB catalog row';
    END IF;
    RETURN NEW;
END
$$;

CREATE FUNCTION phydb_evidence._immutable_version_key() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF (NEW.id, NEW.root, NEW.version) IS DISTINCT FROM (OLD.id, OLD.root, OLD.version) THEN
        RAISE EXCEPTION USING ERRCODE = '23503', MESSAGE = 'PhyDB catalog identity is immutable';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER heads_version_binding BEFORE INSERT OR UPDATE OF id,version,root
ON phydb_evidence._heads FOR EACH ROW EXECUTE FUNCTION phydb_evidence._check_version_binding();
CREATE TRIGGER floor_version_binding BEFORE INSERT OR UPDATE OF id,version,root
ON phydb_evidence._floor FOR EACH ROW EXECUTE FUNCTION phydb_evidence._check_version_binding();
CREATE TRIGGER versions_identity BEFORE UPDATE OF id,root,version
ON phydb_evidence._versions FOR EACH ROW EXECUTE FUNCTION phydb_evidence._immutable_version_key();
REVOKE ALL ON FUNCTION phydb_evidence._check_version_binding(), phydb_evidence._immutable_version_key() FROM PUBLIC;
