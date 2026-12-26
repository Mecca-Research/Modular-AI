#include "bcir_tensor.h"
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
static double now(){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
static float*rnd(size_t n,float s){float*p=aligned_alloc(64,((n*4+63)/64)*64);for(size_t i=0;i<n;i++)p[i]=((float)rand()/RAND_MAX*2-1)*s;return p;}
int main(int argc,char**argv){
  size_t n=2048,d=atoi(argv[1]),f=atoi(argv[2]); unsigned T=4;
  size_t psz=bcir_tensor_pool_size(T); bcir_tensor_pool*pool=bcir_tensor_pool_init(aligned_alloc(64,(psz+63)/64*64),psz,T);
  float*X=rnd(n*d,2),*Wg=rnd(f*d,.05f),*Wu=rnd(f*d,.05f),*G=rnd(n*f,1),*U=rnd(n*f,1),*GU=rnd(n*2*f,1),*Wgu=rnd(2*f*d,.05f);
  bcir_tensor_mm_call c[2]; for(int q=0;q<2;q++){c[q].ta=0;c[q].tb=1;c[q].m=n;c[q].n=f;c[q].k=d;c[q].alpha=1;c[q].a=X;c[q].b=q?Wu:Wg;c[q].beta=0;c[q].c=q?U:G;}
  size_t ws=bcir_tensor_mm_bf16_group_workspace(NULL,0,c,2)*2+4096; void*w=aligned_alloc(64,(ws+63)/64*64);
  size_t ws1=bcir_tensor_mm_bf16_workspace(n,2*f,d)+4096; void*w1=aligned_alloc(64,(ws1+63)/64*64);
  double fl=2.0*n*2*f*d; int r; double t;
  for(int rep=0;rep<3;rep++){
  bcir_tensor_mm_group_variant_pool(pool,3,0,NULL,0,c,2,NULL,w,ws); r=0;t=now(); do{bcir_tensor_mm_group_variant_pool(pool,3,0,NULL,0,c,2,NULL,w,ws);r++;}while(now()-t<1); t=(now()-t)/r;
  printf("group of 2 (gate,up)     %.2f ms %.0f GF/s\n",t*1e3,fl/t/1e9);
  bcir_tensor_mm_bf16_pool(pool,0,1,n,2*f,d,1,X,Wgu,0,GU,w1,ws1); r=0;t=now(); do{bcir_tensor_mm_bf16_pool(pool,0,1,n,2*f,d,1,X,Wgu,0,GU,w1,ws1);r++;}while(now()-t<1); t=(now()-t)/r;
  printf("one call n x 2f          %.2f ms %.0f GF/s\n",t*1e3,fl/t/1e9);
  /* single call, timed one at a time like the bench */
  double acc=0; for(int i=0;i<20;i++){ t=now(); bcir_tensor_mm_group_variant_pool(pool,3,0,NULL,0,c,2,NULL,w,ws); acc+=now()-t; }
  printf("group of 2, 20 single    %.2f ms\n",acc/20*1e3);}
  return 0;}
