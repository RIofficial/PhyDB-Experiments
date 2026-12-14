CREATE SCHEMA phydb_dpopt;
REVOKE ALL ON SCHEMA phydb_dpopt FROM PUBLIC;
CREATE FUNCTION phydb_dpopt.solve(bigint[],bigint[],bigint[],bigint[],bigint[],bigint[])
RETURNS bigint[] AS '$libdir/phydb','phydb_dp_solve' LANGUAGE C IMMUTABLE PARALLEL UNSAFE;
CREATE FUNCTION phydb_dpopt.certified(bigint[],bigint[],bigint[],bigint[],bigint[],bigint[])
RETURNS bigint[] AS '$libdir/phydb','phydb_dp_certified' LANGUAGE C IMMUTABLE PARALLEL UNSAFE;
CREATE FUNCTION phydb_dpopt.verify(bigint[],bigint[],bigint[],bigint[],bigint[],bigint[],bigint[])
RETURNS boolean AS '$libdir/phydb','phydb_dp_verify' LANGUAGE C IMMUTABLE PARALLEL UNSAFE;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA phydb_dpopt FROM PUBLIC;
