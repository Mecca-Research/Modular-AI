/* BCIR's own C bf16 GEMM, alone, at the exact GEMM shapes of the SwiGLU block (n=2048). */
#include "bcir_tensor.h"
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
static double now(){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
static float*rnd(size_t n){float*p=aligned_alloc(64,((n*4+63)/64)*64);for(size_t i=0;i<n;i++)p[i]=(float)rand()/RAND_MAX-0.5f;return p;}
int main(int argc,char**argv){
  size_t N=2048, d=atoi(argv[1]), f=atoi(argv[2]);
  /* ta tb m n k : name */
  struct { int ta,tb; size_t m,n,k; const char*nm; } s[]={
    {0,1,N,2*f,d,"gate+up  X Wgu^T  (n x 2f x d)"},
    {0,1,N,d,f,  "down     H Wd^T   (n x d x f)"},
    {0,0,N,f,d,  "dh       dY Wd    (n x f x d)"},
    {1,0,d,f,N,  "dWd      dY^T H   (d x f x n)"},
    {0,0,N,d,f,  "dX part  dG Wg    (n x d x f)"},
    {1,0,f,d,N,  "dWg      dG^T X   (f x d x n)"}};
  unsigned T=4; size_t psz=bcir_tensor_pool_size(T); void*pm=aligned_alloc(64,(psz+63)/64*64); bcir_tensor_pool*pool=bcir_tensor_pool_init(pm,psz,T);
  printf("d=%zu f=%zu n=%zu; BCIR bcir_tensor_mm_bf16_pool, 4 threads, GFLOP/s (packs each call)\n",d,f,N);
  for(unsigned i=0;i<sizeof s/sizeof*s;i++){ size_t m=s[i].m,n=s[i].n,k=s[i].k; float*a=rnd(m*k),*b=rnd(k*n),*c=rnd(m*n); double fl=2.0*m*n*k;
    size_t ws=bcir_tensor_mm_bf16_workspace(m,n,k); void*w=aligned_alloc(64,(ws+63)/64*64);
    bcir_tensor_mm_bf16_pool(pool,s[i].ta,s[i].tb,m,n,k,1.f,a,b,0.f,c,w,ws); int r=0; double t=now();
    do{ bcir_tensor_mm_bf16_pool(pool,s[i].ta,s[i].tb,m,n,k,1.f,a,b,0.f,c,w,ws); r++; }while(now()-t<1.5); t=(now()-t)/r;
    printf("  %-34s %7.2f ms %7.0f GF/s\n",s[i].nm,t*1e3,fl/t/1e9); free(a);free(b);free(c);free(w);}
  bcir_tensor_pool_stop(pool); return 0;}
