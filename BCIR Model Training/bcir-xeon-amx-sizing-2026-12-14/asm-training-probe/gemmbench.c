#include "bcir_tensor.h"
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
static double now(){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
static float*rnd(size_t n){float*p=aligned_alloc(64,((n*4+63)/64)*64);for(size_t i=0;i<n;i++)p[i]=(float)rand()/RAND_MAX-0.5f;return p;}
int main(int argc,char**argv){
  size_t shapes[][5]={{0,0,1024,1024,1024},{0,0,1024,4096,1024},{1,0,1024,1024,1024},{0,1,1024,1024,4096},{0,0,256,1024,1024}};
  unsigned T=4; size_t psz=bcir_tensor_pool_size(T); void*pm=aligned_alloc(64,(psz+63)/64*64); bcir_tensor_pool*pool=bcir_tensor_pool_init(pm,psz,T);
  printf("kblock variants mask=%d bf16 variants mask=%d fused mask=%d pool threads=%u\n",bcir_tensor_mm_kblock_variants(),bcir_tensor_mm_bf16_variants(),bcir_tensor_mm_fused_variants(),bcir_tensor_pool_threads(pool));
  for(unsigned s=0;s<sizeof shapes/sizeof*shapes;s++){ int ta=shapes[s][0],tb=shapes[s][1]; size_t m=shapes[s][2],n=shapes[s][3],k=shapes[s][4];
    float*a=rnd(m*k),*b=rnd(k*n),*c=rnd(m*n); double fl=2.0*m*n*k; size_t ws=bcir_tensor_mm_bf16_workspace(m,n,k); void*w=aligned_alloc(64,(ws+63)/64*64);
    printf("shape ta=%d tb=%d m=%zu n=%zu k=%zu (GFLOP/s)\n",ta,tb,m,n,k);
    #define TIME(label,expr) do{ expr; int r=0; double t=now(); do{ expr; r++; }while(now()-t<1.0); t=(now()-t)/r; printf("  %-28s %8.1f\n",label,fl/t/1e9);}while(0)
    TIME("v1 mm_pool 4T", bcir_tensor_mm_pool(pool,ta,tb,m,n,k,1.f,a,b,0.f,c));
    TIME("v2 fused_pool 4T", bcir_tensor_mm_fused_pool(pool,ta,tb,m,n,k,1.f,a,b,0.f,c));
    for(int v=1;v<=4;v<<=1){ char l[64]; snprintf(l,64,"v3 kblock variant%d 1T",v); TIME(l, bcir_tensor_mm_kblock_variant(v,ta,tb,m,n,k,1.f,a,b,0.f,c)); }
    TIME("v3 kblock_pool 4T", bcir_tensor_mm_kblock_pool(pool,ta,tb,m,n,k,1.f,a,b,0.f,c));
    for(int v=4;v<=8;v<<=1){ char l[64]; snprintf(l,64,"bf16 variant%d 1T",v); TIME(l, bcir_tensor_mm_bf16_variant(v,ta,tb,m,n,k,1.f,a,b,0.f,c,w,ws)); }
    TIME("bf16_pool 4T (best variant)", bcir_tensor_mm_bf16_pool(pool,ta,tb,m,n,k,1.f,a,b,0.f,c,w,ws));
    free(a);free(b);free(c);free(w);}
  bcir_tensor_pool_stop(pool); return 0;}
