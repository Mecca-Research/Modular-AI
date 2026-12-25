#define _GNU_SOURCE
#include <immintrin.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <pthread.h>
#include <time.h>
#include <unistd.h>
#include <sys/syscall.h>
#define ARCH_REQ_XCOMP_PERM 0x1023
#define XFEATURE_XTILEDATA 18
static double now(){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
typedef struct __attribute__((packed)) { uint8_t palette, start; uint8_t r[14]; uint16_t colsb[16]; uint8_t rows[16]; } cfg_t;
static uint16_t A[16*32] __attribute__((aligned(64))), B[16*32] __attribute__((aligned(64)));
static float C[16*16] __attribute__((aligned(64)));
static int8_t Ai[16*64] __attribute__((aligned(64))), Bi[16*64] __attribute__((aligned(64)));
typedef struct{int kind; double r;} arg_t;
static void* run(void*p){ arg_t*a=p;
  if(syscall(SYS_arch_prctl, ARCH_REQ_XCOMP_PERM, XFEATURE_XTILEDATA)){perror("arch_prctl"); a->r=-1; return 0;}
  cfg_t c; memset(&c,0,sizeof c); c.palette=1;
  for(int i=0;i<8;i++){c.colsb[i]=64;c.rows[i]=16;}
  _tile_loadconfig(&c);
  long n=20000000; double t;
  if(a->kind==0){
    _tile_loadd(4,A,64); _tile_loadd(5,B,64); _tile_loadd(6,A,64); _tile_loadd(7,B,64);
    _tile_zero(0);_tile_zero(1);_tile_zero(2);_tile_zero(3);
    t=now();
    for(long i=0;i<n;i++){ _tile_dpbf16ps(0,4,5); _tile_dpbf16ps(1,4,7); _tile_dpbf16ps(2,6,5); _tile_dpbf16ps(3,6,7); }
    t=now()-t; _tile_stored(0,C,64);
    a->r = n*4.0*16*16*32*2/t/1e9; // FLOP per TDPBF16PS = 16*16*32*2
  } else {
    _tile_loadd(4,Ai,64); _tile_loadd(5,Bi,64); _tile_loadd(6,Ai,64); _tile_loadd(7,Bi,64);
    _tile_zero(0);_tile_zero(1);_tile_zero(2);_tile_zero(3);
    t=now();
    for(long i=0;i<n;i++){ _tile_dpbssd(0,4,5); _tile_dpbssd(1,4,7); _tile_dpbssd(2,6,5); _tile_dpbssd(3,6,7); }
    t=now()-t; _tile_stored(0,C,64);
    a->r = n*4.0*16*16*64*2/t/1e9;
  }
  _tile_release(); return 0;}
int main(){ int nt=sysconf(_SC_NPROCESSORS_ONLN);
  for(int k=0;k<2;k++) for(int T=1;T<=nt;T+=nt-1){ pthread_t th[64]; arg_t a[64]; double tot=0;
    for(int i=0;i<T;i++){a[i].kind=k;pthread_create(&th[i],0,run,&a[i]);}
    for(int i=0;i<T;i++){pthread_join(th[i],0);tot+=a[i].r;}
    printf("amx_%s %dT %.0f G%s/s\n",k?"int8":"bf16",T,tot,k?"OP":"FLOP"); }
}
