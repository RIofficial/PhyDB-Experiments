#include "r05_control.hpp"
namespace r05 { thread_local Context* current=nullptr; }
namespace {
struct Scope { r05::Context* old; Scope(r05::Context& c):old(r05::current){r05::current=&c;} ~Scope(){r05::current=old;} };
template<class F> int run(F f,phydb_r05_cancel cb,void*arg,uint64_t limit,phydb_r05_stats* stats) noexcept {
    if(stats)*stats={};
    if(r05::current) return -2;
    r05::Context c{cb,arg,limit}; Scope scope(c); int rc=-2;
    try {r05::sample(c);rc=f();r05::sample(c);}catch(...){rc=-2;}
    if(stats)*stats=c.st;
    return c.st.reason==1?-4:c.st.reason==2?-5:rc;
}
}
extern "C" int phydb_r05_solve(const p84_query*q,int flags,int64_t*out,size_t cap,int*used,phydb_r05_cancel cb,void*arg,uint64_t limit,phydb_r05_stats*stats){
    if(used)*used=0;
    int rc=run([&]{return p84_solve(q,flags,out,cap,used);},cb,arg,limit,stats);
    if(rc&&used)*used=0;return rc;
}
extern "C" int phydb_r05_check(const p84_query*q,p84_span p,phydb_r05_cancel cb,void*arg,uint64_t limit,phydb_r05_stats*stats){
    return run([&]{return p84_check(q,p);},cb,arg,limit,stats);
}
