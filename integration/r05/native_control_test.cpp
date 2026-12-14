#include "r05_control.h"
#include <vector>
#include <cassert>
#include <thread>
#include <iostream>
struct Test {
    int n,k,m;std::vector<int64_t> o,x,f,e,l,h,p;
    p84_query q{};
    Test(int n_,int width,bool cycle):n(n_),k(n*width),m(n-1+cycle),o(n+1),x(k),f(k),l(n,0),h(n,width-1),p(4194304) {
        for(int i=0;i<=n;i++)o[i]=i*width;
        for(int i=0;i<k;i++){x[i]=i%width;f[i]=(i*773LL%931);}
        for(int i=0;i<n-1;i++)e.insert(e.end(),{i,i+1,width,2});if(cycle)e.insert(e.end(),{0,n-1,width,2});
        auto s=[](const auto& a){return p84_span{a.data(),a.size()};};q={n,k,m,s(o),s(x),s(f),s(e),s(l),s(h)};
    }
};
static int cancel(void*arg){auto*p=static_cast<int*>(arg);return --*p<=0;}
static void run(int n,int k,bool cycle,int flag){
    Test t(n,k,cycle);int used=0;phydb_r05_stats s{};
    assert(phydb_r05_solve(&t.q,flag,t.p.data(),t.p.size(),&used,nullptr,nullptr,0,&s)==0);
    auto len=used;auto ticks=s.ticks;assert(ticks>100);
    std::vector<int64_t> ref(t.p.begin(),t.p.begin()+used);
    assert(phydb_r05_check(&t.q,{ref.data(),ref.size()},nullptr,nullptr,0,&s)==1);
    for(int r=0;r<12;r++){
        int cb=2;
        assert(phydb_r05_solve(&t.q,flag,t.p.data(),t.p.size(),&used,cancel,&cb,0,&s)==-4&&used==0&&s.reason==1);
        assert(phydb_r05_solve(&t.q,flag,t.p.data(),t.p.size(),&used,nullptr,nullptr,100,&s)==-5&&used==0&&s.ticks==100);
        cb=1;assert(phydb_r05_check(&t.q,{ref.data(),ref.size()},cancel,&cb,0,&s)==-4);
        assert(phydb_r05_check(&t.q,{ref.data(),ref.size()},nullptr,nullptr,100,&s)==-5);
        assert(phydb_r05_solve(&t.q,flag,t.p.data(),t.p.size(),&used,nullptr,nullptr,0,&s)==0&&used==len);
        assert(std::equal(ref.begin(),ref.end(),t.p.begin()));
    }
}
int main(){std::thread a([]{run(64,16,true,0);});std::thread b([]{run(128,32,false,0);});run(10,16,true,2);run(10,16,true,6);a.join();b.join();std::cout<<"192 control failures, 48 post-cancel solves, four paths passed\n";}
