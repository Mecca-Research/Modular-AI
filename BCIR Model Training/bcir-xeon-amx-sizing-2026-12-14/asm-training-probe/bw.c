#define _GNU_SOURCE
#include <immintrin.h>
#include <stdio.h>
#include <stdlib.h>
#include <pthread.h>
#include <time.h>
#include <unistd.h>
static double now(){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
typedef struct{float*p; size_t n; long reps; int mode; double gbs; pthread_barrier_t*b;} arg_t;
static void* run(void*v){ arg_t*a=v; float*p=a->p; size_t n=a->n;
  for(size_t i=0;i<n;i++)p[i]=1.0f;
  pthread_barrier_wait(a->b);
  double t=now(); __m512 s0=_mm512_setzero_ps(),s1=s0,s2=s0,s3=s0;
  for(long r=0;r<a->reps;r++){
    if(a->mode==0){ for(size_t i=0;i<n;i+=64){ s0=_mm512_add_ps(s0,_mm512_load_ps(p+i)); s1=_mm512_add_ps(s1,_mm512_load_ps(p+i+16)); s2=_mm512_add_ps(s2,_mm512_load_ps(p+i+32)); s3=_mm512_add_ps(s3,_mm512_load_ps(p+i+48)); } }
    else { __m512 k=_mm512_set1_ps(1.0001f); for(size_t i=0;i<n;i+=32){ _mm512_store_ps(p+i,_mm512_mul_ps(_mm512_load_ps(p+i),k)); _mm512_store_ps(p+i+16,_mm512_mul_ps(_mm512_load_ps(p+i+16),k)); } }
  }
  t=now()-t; float s=_mm512_reduce_add_ps(_mm512_add_ps(_mm512_add_ps(s0,s1),_mm512_add_ps(s2,s3))); if(s==1.5f)puts("");
  a->gbs = (double)n*4*a->reps*(a->mode?2:1)/t/1e9; return 0;}
int main(int argc,char**argv){ int nt=sysconf(_SC_NPROCESSORS_ONLN);
  size_t sizes_kb[]={16,32,40,64,256,1024,1536,2048,4096,8192,16384,32768,65536,131072,262144,524288,1048576,2097152};
  printf("%-10s %10s %10s %10s %10s\n","per-thread","read_1T","read_4T","rmw_1T","rmw_4T");
  for(unsigned si=0;si<sizeof sizes_kb/sizeof*sizes_kb;si++){ size_t kb=sizes_kb[si]; double r[4]; int idx=0;
   for(int mode=0;mode<2;mode++) for(int T=1;T<=nt;T+=nt-1){
    if(kb*T>4L*1024*1024) {r[idx++]=0; continue;}
    pthread_t th[64]; arg_t a[64]; pthread_barrier_t b; pthread_barrier_init(&b,0,T);
    size_t n=kb*1024/4; long reps = (long)(4e9/(kb*1024.0)); if(reps<2)reps=2;
    for(int i=0;i<T;i++){ a[i].p=aligned_alloc(64,n*4); a[i].n=n; a[i].reps=reps; a[i].mode=mode; a[i].b=&b; pthread_create(&th[i],0,run,&a[i]); }
    double tot=0; for(int i=0;i<T;i++){pthread_join(th[i],0); tot+=a[i].gbs; free(a[i].p);} r[idx++]=tot; }
   printf("%-8zuKB %10.1f %10.1f %10.1f %10.1f\n",kb,r[0],r[1],r[2],r[3]); fflush(stdout);}
}
