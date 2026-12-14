-- Keep all statement-local storage and pin checks. Cache only exact proof verification.
CREATE OR REPLACE FUNCTION phydb_readopt._math_result(bigint[],bigint[],bigint[],bigint[],bigint[],bigint[],bigint[])
RETURNS bigint[] AS '$libdir/phydb','phydb_result_memo' LANGUAGE C IMMUTABLE STRICT PARALLEL UNSAFE;
REVOKE ALL ON FUNCTION phydb_readopt._math_result(bigint[],bigint[],bigint[],bigint[],bigint[],bigint[],bigint[]) FROM PUBLIC;