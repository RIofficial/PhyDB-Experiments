#pragma once
#include "core84.h"
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Callback must return normally, must not throw, longjmp, or call back into core.
 * max_ticks=0: unlimited. Poll interval fixed at 1024 instrumented loop checks.
 * -4 cancellation, -5 work quota, -2 unexpected resource failure.
 * On any solve failure, used=0; partial output must not be consumed.
 * Verification returns 1 accepted, 0 rejected, or negative control error. */
typedef int (*phydb_r05_cancel)(void *);
typedef struct { uint64_t ticks, polls; int reason; } phydb_r05_stats;
int phydb_r05_solve(const p84_query*,int,int64_t*,size_t,int*,phydb_r05_cancel,void*,uint64_t,phydb_r05_stats*);
int phydb_r05_check(const p84_query*,p84_span,phydb_r05_cancel,void*,uint64_t,phydb_r05_stats*);
#ifdef __cplusplus
}
#endif
