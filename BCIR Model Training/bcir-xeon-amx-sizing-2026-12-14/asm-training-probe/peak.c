#define _GNU_SOURCE
#include <immintrin.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>
#include <time.h>
#include <unistd.h>
#include <sys/syscall.h>
static double now(){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
#define ITERS 50000000L
static double freq_est(){ // dependent integer add chain: 1 cycle each
  long x=3; double t=now();
  for(long i=0;i<ITERS;i++){ __asm__ volatile("imul %0,%0\n\timul %0,%0\n\timul %0,%0\n\timul %0,%0":"+r"(x)); }
  t=now()-t; return 3*4.0*ITERS/t;
}
typedef struct{int kind; double gflops;} arg_t;
static void* fma_run(void*p){ arg_t*a=p; long n=20000000L;
  double t=now();
  if(a->kind==256){
    __m256 c[12]; for(int i=0;i<12;i++)c[i]=_mm256_set1_ps(0.f);
    __m256 x=_mm256_set1_ps(1.0001f), y=_mm256_set1_ps(0.9999f);
    for(long i=0;i<n;i++){
      #pragma GCC unroll 12
      for(int j=0;j<12;j++) c[j]=_mm256_fmadd_ps(x,y,c[j]);
      __asm__ volatile(""::"x"(c[0]));
    }
    float s=0; for(int i=0;i<12;i++){float b[8];_mm256_storeu_ps(b,c[i]);s+=b[0];} if(s==1234.5f)puts("");
    t=now()-t; a->gflops = n*12.0*8*2/t/1e9;
  } else {
    __m512 c[16]; for(int i=0;i<16;i++)c[i]=_mm512_set1_ps(0.f);
    __m512 x=_mm512_set1_ps(1.0001f), y=_mm512_set1_ps(0.9999f);
    for(long i=0;i<n;i++){
      #pragma GCC unroll 16
      for(int j=0;j<16;j++) c[j]=_mm512_fmadd_ps(x,y,c[j]);
      __asm__ volatile(""::"v"(c[0]));
    }
    float s=0; for(int i=0;i<16;i++)s+=_mm512_reduce_add_ps(c[i]); if(s==1234.5f)puts("");
    t=now()-t; a->gflops = n*16.0*16*2/t/1e9;
  }
  return 0;}
static double run_threads(int kind,int nt){ pthread_t th[64]; arg_t a[64]; double tot=0;
  for(int i=0;i<nt;i++){a[i].kind=kind; pthread_create(&th[i],0,fma_run,&a[i]);}
  for(int i=0;i<nt;i++){pthread_join(th[i],0); tot+=a[i].gflops;} return tot;}
int main(){
  int nt=sysconf(_SC_NPROCESSORS_ONLN);
  double f=freq_est(); printf("est_core_clock_GHz %.3f\n",f/1e9);
  for(int k=256;k<=512;k+=256){ printf("fp32_fma_%d 1T %.1f GFLOP/s  (%.1f FLOP/cycle)\n",k,run_threads(k,1),run_threads(k,1)*1e9/f);
     printf("fp32_fma_%d %dT %.1f GFLOP/s\n",k,nt,run_threads(k,nt)); }
  return 0;}
