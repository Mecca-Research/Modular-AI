/* extcheck: AMX policy (bcir_prec_policy_amx) against ABI 6's FP32 reference on byte-level text.
 * usage: extcheck corpus width layers heads kvheads ff batch time steps pattern threads rope lr [mode]
 *   mode 0: first-batch forward/gradient diffs + both trained `steps` steps, losses and held-out CE
 *   mode 1: AMX policy, threads 1 vs `threads`: `steps` steps, weights compared bit for bit
 *   mode 2: as 0, the AMX policy with the four linear GEMMs FP32 (the port's own parts alone)
 *   mode 3: as 0, ABI 6's default with the four linear GEMMs BF16_NDT (ABI 6's own bf16 policy)
 *   mode 4: as 0, ABI 6's default with the FP64 guard off (pure binary32): the run-to-run noise floor
 *   optional 16th argument: the init seed (default 1234)
 *   pattern chars as extbench: g GQA, s SWA, d DeltaNet, k KDA, m MLA, 2 GDN-2 (repeating) */
#include "bcir_mixer_ext.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
static double now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
static unsigned char *corp; static size_t clen, ctrain;
static void batch(size_t B, size_t T, uint64_t step, uint32_t *tok, uint32_t *tgt, int heldout){
  uint64_t r = 0x9E3779B97F4A7C15ULL * (step + 1) + (heldout ? 77 : 0);
  size_t lo = heldout ? ctrain : 0, span = (heldout ? clen - ctrain : ctrain) - T - 1;
  for(size_t b=0;b<B;b++){ r ^= r<<13; r ^= r>>7; r ^= r<<17; size_t o = lo + (size_t)(r % span);
    for(size_t t=0;t<T;t++){ tok[b*T+t]=corp[o+t]; tgt[b*T+t]=corp[o+t+1]; } }
}
static bcir_ext_spec mkspec(char**a){
  bcir_ext_spec sp; memset(&sp,0,sizeof sp);
  sp.vocab=256; sp.width=atoi(a[2]); sp.layers=atoi(a[3]); sp.heads=atoi(a[4]); sp.kvheads=atoi(a[5]); sp.ff=atoi(a[6]);
  sp.batch=atoi(a[7]); sp.time=atoi(a[8]); sp.threads=atoi(a[11]); sp.rope_base=10000.0; sp.rms_eps=1e-5;
  sp.swa_window=64; sp.delta_chunk=64; sp.mla_dc=sp.width/2; sp.mla_dr=16; sp.init_policy=BCIR_INIT_MUP_V1;
  sp.mup_d_base=sp.width; sp.seed=1234; const char*pat=a[10]; size_t pl=strlen(pat); int rope=atoi(a[12]);
  for(uint32_t l=0;l<sp.layers;l++){char c=pat[l%pl]; sp.layer_mixer[l]=c=='s'?BCIR_MIXER_SWA:c=='d'?BCIR_MIXER_DELTANET:c=='k'?BCIR_MIXER_KDA:c=='m'?BCIR_MIXER_MLA:c=='2'?BCIR_MIXER_GDN2:BCIR_MIXER_GQA; sp.layer_use_rope[l]=rope;}
  return sp;
}
int main(int argc,char**argv){
  if(argc<14){fprintf(stderr,"usage: corpus width layers heads kvheads ff batch time steps pattern threads rope lr [mode]\n");return 2;}
  FILE*f=fopen(argv[1],"rb"); if(!f){perror("corpus");return 2;} fseek(f,0,SEEK_END); clen=ftell(f); rewind(f);
  corp=malloc(clen); if(fread(corp,1,clen,f)!=clen) return 2; fclose(f); ctrain=clen/20*19;
  bcir_ext_spec sp=mkspec(argv); size_t steps=atoi(argv[9]); double lr=atof(argv[13]); int mode=argc>14?atoi(argv[14]):0; if(argc>15) sp.seed=(uint64_t)atoll(argv[15]);
  size_t N=(size_t)sp.batch*sp.time; uint32_t*tok=malloc(N*4*steps),*tgt=malloc(N*4*steps);
  for(size_t s=0;s<steps;s++) batch(sp.batch,sp.time,s,tok+s*N,tgt+s*N,0);
  bcir_adamw_params opt={lr,0.9,0.95,1e-8,0.1,1.0};
  double *lrs=malloc(steps*sizeof(double)); for(size_t s=0;s<steps;s++){ double w=steps/50.0+1; double x=s<w? (s+1)/w : 0.1+0.9*0.5*(1+cos(M_PI*(s-w)/(steps-w))); lrs[s]=lr*x; }
  bcir_prec_policy pr, pa; bcir_prec_policy_default(&pr); bcir_prec_policy_amx(&pa);
  if(mode==2){ pa.attn_fwd_gemm=pa.attn_bwd_gemm=pa.mlp_fwd_gemm=pa.mlp_bwd_gemm=0; } /* the port's own parts only */
  if(mode==4){ bcir_prec_policy_default(&pa); pa.fp64_guard_mode=0; } /* ABI 6 FP32 without the FP64 guard: the noise floor */
  if(mode==3){ bcir_prec_policy_default(&pa); pa.attn_fwd_gemm=pa.attn_bwd_gemm=pa.mlp_fwd_gemm=pa.mlp_bwd_gemm=1; } /* ABI 6's bf16 linears only */
  if(mode==1){
    bcir_ext_spec s1=sp; s1.threads=1;
    bcir_ext_model*m1=bcir_ext_create(&s1,&pa),*m2=bcir_ext_create(&sp,&pa);
    bcir_ext_step_metrics*e1=calloc(steps,sizeof*e1),*e2=calloc(steps,sizeof*e2);
    int r1=bcir_ext_train_loop(m1,tok,tgt,NULL,lrs,steps,&opt,e1), r2=bcir_ext_train_loop(m2,tok,tgt,NULL,lrs,steps,&opt,e2);
    size_t np=bcir_ext_param_count(m1); int same=!memcmp(bcir_ext_weights_ptr(m1),bcir_ext_weights_ptr(m2),np*4); int lsame=1;
    for(size_t s=0;s<steps;s++) if(e1[s].loss!=e2[s].loss||e1[s].grad_norm!=e2[s].grad_norm) lsame=0;
    printf("threads pat=%s 1T vs %uT: rc=%d/%d weights_identical=%d losses_identical=%d loss_last=%.6f\n",argv[10],sp.threads,r1,r2,same,lsame,e1[steps-1].loss);
    return !(same&&lsame&&!r1&&!r2);
  }
  bcir_ext_model*mr=bcir_ext_create(&sp,&pr),*ma=bcir_ext_create(&sp,&pa);
  if(!mr||!ma){fprintf(stderr,"create refused\n");return 1;}
  size_t np=bcir_ext_param_count(mr), V=sp.vocab;
  if(memcmp(bcir_ext_weights_ptr(mr),bcir_ext_weights_ptr(ma),np*4)){fprintf(stderr,"init differs\n");return 1;}
  float*lr_=malloc(N*V*4),*la=malloc(N*V*4);
  bcir_ext_forward(mr,tok,sp.time,lr_); bcir_ext_forward(ma,tok,sp.time,la);
  double mx=0,mean=0,ref=0; for(size_t i=0;i<N*V;i++){double dd=fabs((double)lr_[i]-la[i]); if(dd>mx)mx=dd; mean+=dd; ref+=fabs(lr_[i]);}
  double l0r,l0a; uint64_t su; bcir_ext_loss_backward(mr,tok,tgt,sp.time,0,&l0r,&su); bcir_ext_loss_backward(ma,tok,tgt,sp.time,0,&l0a,&su);
  const float*gr=bcir_ext_grads_fp32_ptr(mr),*ga=bcir_ext_grads_fp32_ptr(ma); double dot=0,nr=0,na=0,nd=0;
  for(size_t i=0;i<np;i++){dot+=(double)gr[i]*ga[i]; nr+=(double)gr[i]*gr[i]; na+=(double)ga[i]*ga[i]; nd+=((double)gr[i]-ga[i])*((double)gr[i]-ga[i]);}
  printf("pat=%s rope=%s params=%.2fM  logits: max|d|=%.3e mean|d|=%.3e (mean|ref|=%.3e)  loss0 ref=%.6f amx=%.6f d=%.2e  grad: cos=%.6f relL2=%.3e\n",
    argv[10],argv[12],np/1e6,mx,mean/(N*V),ref/(N*V),l0r,l0a,l0a-l0r,dot/sqrt(nr*na),sqrt(nd/nr));
  bcir_ext_step_metrics*er=calloc(steps,sizeof*er),*ea=calloc(steps,sizeof*ea);
  double t=now(); int rr=bcir_ext_train_loop(mr,tok,tgt,NULL,lrs,steps,&opt,er); double tr=now()-t;
  t=now(); int ra=bcir_ext_train_loop(ma,tok,tgt,NULL,lrs,steps,&opt,ea); double ta=now()-t;
  size_t ne=8; uint32_t*etok=malloc(N*4*ne),*etgt=malloc(N*4*ne); for(size_t s=0;s<ne;s++) batch(sp.batch,sp.time,s,etok+s*N,etgt+s*N,1);
  bcir_ext_eval_result evr,eva; bcir_ext_evaluate(mr,etok,etgt,ne,sp.time,&evr); bcir_ext_evaluate(ma,etok,etgt,ne,sp.time,&eva);
  double maxdl=0; for(size_t s=0;s<steps;s++){ double dd=fabs(ea[s].loss-er[s].loss); if(s>=steps/2 && dd>maxdl) maxdl=dd; }
  double avr=0,ava=0; size_t k0=steps-steps/10; for(size_t s=k0;s<steps;s++){avr+=er[s].loss;ava+=ea[s].loss;} avr/=steps-k0; ava/=steps-k0;
  printf("  train %zu steps rc=%d/%d: loss first ref=%.4f amx=%.4f; last-10%% mean ref=%.4f amx=%.4f (d=%+.4f); max|d| 2nd half=%.4f; held-out CE ref=%.4f amx=%.4f (d=%+.4f) bits/byte ref=%.4f amx=%.4f; tok/s ref=%.0f amx=%.0f (x%.2f)\n",
    steps,rr,ra,er[0].loss,ea[0].loss,avr,ava,ava-avr,maxdl,evr.ce,eva.ce,eva.ce-evr.ce,evr.ce/M_LN2,eva.ce/M_LN2,N*steps/tr,N*steps/ta,tr/ta);
  for(size_t s=0;s<steps;s+= steps/10>0?steps/10:1) printf("    step %4zu loss ref=%.4f amx=%.4f\n",s,er[s].loss,ea[s].loss);
  return 0;
}
