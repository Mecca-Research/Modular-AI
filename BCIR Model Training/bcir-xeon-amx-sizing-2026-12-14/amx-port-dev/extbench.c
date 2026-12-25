/* extbench: ABI 6 MIXER-EXT training throughput. Random tokens, speed + loss only.
 * usage: extbench width layers heads kvheads ff batch time steps pattern gemm guard threads online [seed]
 *   pattern: one char per layer, repeating: g=GQA s=SWA d=DeltaNet k=KDA m=MLA 2=GDN-2
 *   gemm: 0 FP32 KBLOCK, 1 BF16 NDT linears (AMX where admitted), 2 bcir_prec_policy_amx (-DEXT_AMX); guard: 0 off, 1 conditional, 2 always */
#include "bcir_mixer_ext.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
static double now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
int main(int argc,char**argv){
  if(argc<14){fprintf(stderr,"usage: width layers heads kvheads ff batch time steps pattern gemm guard threads online [seed]\n");return 1;}
  bcir_ext_spec sp; memset(&sp,0,sizeof sp);
  sp.vocab=8192; sp.width=atoi(argv[1]); sp.layers=atoi(argv[2]); sp.heads=atoi(argv[3]); sp.kvheads=atoi(argv[4]);
  sp.ff=atoi(argv[5]); sp.batch=atoi(argv[6]); sp.time=atoi(argv[7]); int steps=atoi(argv[8]); const char*pat=argv[9];
  int gk=atoi(argv[10]), guard=atoi(argv[11]); sp.threads=atoi(argv[12]); sp.online_softmax=atoi(argv[13]);
  sp.seed=argc>14?strtoull(argv[14],0,0):42; sp.rope_base=10000.0; sp.rms_eps=1e-5;
  sp.swa_window=128; sp.delta_chunk=64; sp.mla_dc=sp.width/2; sp.mla_dr=16; sp.gate_rank=0;
  sp.init_policy=BCIR_INIT_MUP_V1; sp.mup_d_base=256;
  size_t pl=strlen(pat);
  for(uint32_t l=0;l<sp.layers;l++){char c=pat[l%pl]; uint32_t k=c=='s'?BCIR_MIXER_SWA:c=='d'?BCIR_MIXER_DELTANET:c=='k'?BCIR_MIXER_KDA:c=='m'?BCIR_MIXER_MLA:c=='2'?BCIR_MIXER_GDN2:BCIR_MIXER_GQA; sp.layer_mixer[l]=k; sp.layer_use_rope[l]=1;}
  bcir_prec_policy pol;
#ifdef EXT_AMX
  if(gk==2||gk==3) { bcir_prec_policy_amx(&pol); if(gk==3) pol.delta_core=0; } else
#endif
  { bcir_prec_policy_default(&pol); pol.attn_fwd_gemm=pol.attn_bwd_gemm=pol.mlp_fwd_gemm=pol.mlp_bwd_gemm=gk; }
  pol.fp64_guard_mode=guard; pol.opt_kind=BCIR_OPT_FP32;
  double t0=now(); bcir_ext_model*m=bcir_ext_create(&sp,&pol); if(!m){fprintf(stderr,"create refused\n");return 1;}
  double tc=now()-t0; size_t N=(size_t)sp.batch*sp.time;
  uint32_t*tok=malloc(N*4*(steps+1)),*tgt=malloc(N*4*(steps+1)); uint64_t r=sp.seed*7919+1;
  for(size_t i=0;i<N*(steps+1);i++){r=r*6364136223846793005ULL+1442695040888963407ULL;tok[i]=(r>>33)%8192;r=r*6364136223846793005ULL+1442695040888963407ULL;tgt[i]=(r>>33)%8192;}
  bcir_adamw_params opt={3e-4,0.9,0.95,1e-8,0.1,1.0}; bcir_ext_step_metrics*ev=calloc(steps+1,sizeof*ev);
  int rc=bcir_ext_train_loop(m,tok,tgt,NULL,NULL,1,&opt,ev); if(rc){fprintf(stderr,"warmup rc=%d\n",rc);return 1;}
  double t=now(); rc=bcir_ext_train_loop(m,tok+N,tgt+N,NULL,NULL,steps,&opt,ev+1); t=now()-t;
  bcir_ext_mem_stats ms; bcir_ext_get_mem_stats(m,&ms);
  printf("params=%.2fM w=%u L=%u H=%u/%u ff=%u BxT=%ux%u pat=%s gemm=%d guard=%d thr=%u online=%u rc=%d  %.3f s/step  %.1f tok/s  mem=%.2f GiB  loss0=%.4f lossN=%.4f create=%.1fs\n",
    bcir_ext_param_count(m)/1e6,sp.width,sp.layers,sp.heads,sp.kvheads,sp.ff,sp.batch,sp.time,pat,gk,guard,sp.threads,sp.online_softmax,rc,t/steps,N*steps/t,ms.total_bytes/1073741824.0,ev[0].loss,ev[steps].loss,tc);
  bcir_ext_destroy(m); return rc;}
