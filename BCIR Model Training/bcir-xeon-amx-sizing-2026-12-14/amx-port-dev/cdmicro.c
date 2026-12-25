/* micro-benchmark of the KDA/GDN-2 workers: #includes the engine to reach its static workers */
#include "../bcir/runtime/c/bcir_mixer_ext.c"
#include <time.h>
static double nows(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
int main(int argc,char**argv){
  size_t T=256,dh=argc>1?atoi(argv[1]):64,C=argc>2?atoi(argv[2]):64,H=1,B=1,nc=(T+C-1)/C; int g2=1; int reps=argc>3?atoi(argv[3]):20;
  size_t nd=T*dh; float*q=malloc(nd*4),*k=malloc(nd*4),*v=malloc(nd*4),*al=malloc(nd*4),*er=malloc(nd*4),*wr=malloc(nd*4),*y=malloc(nd*4),*dy=malloc(nd*4);
  float*dq=calloc(nd,4),*dk=calloc(nd,4),*dv=calloc(nd,4),*da=calloc(nd,4),*de=calloc(nd,4),*dw=calloc(nd,4);
  uint64_t r=1; for(size_t i=0;i<nd;i++){r=r*6364136223846793005ULL+1;q[i]=((r>>40)/(float)(1<<24)-.5f)*.25f;r=r*6364136223846793005ULL+1;k[i]=((r>>40)/(float)(1<<24)-.5f)*.25f;r=r*6364136223846793005ULL+1;v[i]=(r>>40)/(float)(1<<24)-.5f;
    r=r*6364136223846793005ULL+1;al[i]=.9f+.09f*((r>>40)/(float)(1<<24));er[i]=.5f;wr[i]=.5f;dy[i]=((r>>20)&0xff)/256.f-.5f;}
  double*sprev=calloc(nc*dh*dh,8),*W=calloc(T*dh,8),*S=calloc(dh*dh,8),*g=calloc(C*dh,8),*gam=calloc(C*dh,8),*A=calloc(C*C,8),*qS=calloc(dh,8),*mo=calloc(1,8),*wf=calloc(CD_FAST_WS(dh,C),8);
  uint64_t wc=0; double*dS=calloc(dh*dh,8),*Sh=calloc((C+1)*dh*dh,8),*dP=calloc(dh*dh,8);
  for(int fast=0;fast<2;fast++){
    cdelta_fwd_ctx cc={B,T,H,dh,C,nc,g2,q,k,v,al,NULL,er,wr,sprev,W,y,S,g,gam,A,qS,mo,&wc,wf};
    cdelta_bwd_ctx cb={B,T,H,dh,C,nc,g2,q,k,v,al,NULL,er,wr,dy,sprev,W,dq,dk,dv,da,NULL,de,dw,dS,Sh,dP,qS};
    double t0=nows(); for(int i=0;i<reps;i++) (fast?cdelta_wy_fwd_fast_worker:cdelta_wy_fwd_worker)(&cc,0);
    double t1=nows(); for(int i=0;i<reps;i++) (fast?cdelta_wy_bwd_fast_worker:cdelta_wy_bwd_worker)(&cb,0);
    double t2=nows(); double fl=(double)T*dh*dh*2;
    printf("%s fwd %.3f ms bwd %.3f ms  (per T*dh^2*2 = %.2f / %.2f GFLOP/s-equiv)  y0=%.6g dk0=%.6g\n",fast?"FAST":"REF ",(t1-t0)/reps*1e3,(t2-t1)/reps*1e3,fl/((t1-t0)/reps)*1e-9,fl/((t2-t1)/reps)*1e-9,y[5],dk[7]);
  }
}
