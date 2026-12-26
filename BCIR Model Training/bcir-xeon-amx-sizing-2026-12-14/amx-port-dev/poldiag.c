#include "bcir_mixer_ext.h"
#include "bcir_precision.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
static void fill(uint32_t *t, uint32_t *g, size_t n, uint32_t v, uint64_t r){for(size_t i=0;i<n;++i){r=r*6364136223846793005ULL+1;t[i]=(uint32_t)((r>>33)%v);r=r*6364136223846793005ULL+1;g[i]=(uint32_t)((r>>32)%v);}}
int main(int argc,char**argv){
  int width=argc>1?atoi(argv[1]):64;
  bcir_ext_spec sp; memset(&sp,0,sizeof sp);
  sp.vocab=64; sp.width=width; sp.heads=4; sp.kvheads=2; sp.layers=4; sp.ff=2*width; sp.batch=2; sp.time=24;
  sp.rope_base=10000; sp.rms_eps=1e-5; sp.swa_window=5; sp.delta_chunk=8; sp.mla_dc=width/2; sp.mla_dr=8;
  sp.init_policy=BCIR_INIT_MUP_V1; sp.mup_d_base=16; sp.seed=42; sp.threads=1; sp.gate_rank=8;
  uint32_t mix[4]={BCIR_MIXER_GDN2,BCIR_MIXER_KDA,BCIR_MIXER_GQA,BCIR_MIXER_MLA};
  for(int l=0;l<4;++l){sp.layer_mixer[l]=mix[l];sp.layer_use_rope[l]=1;}
  size_t N=sp.batch*sp.time; uint32_t*tok=malloc(N*4),*tgt=malloc(N*4); fill(tok,tgt,N,sp.vocab,0x5EED);
  const char*names[]={"ref","delta_fast","gemm_bf16","head_bf16","attn_bf16","amx_all"};
  float *g0=NULL; size_t np=0;
  for(int v=0;v<6;++v){
    bcir_prec_policy p; bcir_prec_policy_default(&p); p.opt_kind=BCIR_OPT_FP32;
    if(v==1)p.delta_core=1; if(v==2){p.attn_fwd_gemm=p.attn_bwd_gemm=p.mlp_fwd_gemm=p.mlp_bwd_gemm=BCIR_GEMM_BF16_NDT;}
    if(v==3)p.head_gemm=BCIR_GEMM_BF16_NDT; if(v==4)p.attn_core=1; if(v==5){bcir_prec_policy_amx(&p);p.opt_kind=BCIR_OPT_FP32;}
    bcir_ext_model*m=bcir_ext_create(&sp,&p); double L; uint64_t s;
    bcir_ext_loss_backward(m,tok,tgt,sp.time,0,&L,&s); np=bcir_ext_param_count(m);
    float*g=bcir_ext_grads_fp32_ptr(m);
    if(!g0){g0=malloc(np*4);memcpy(g0,g,np*4);printf("%-10s loss %.6f\n",names[v],L);}
    else{double d=0,a=0,b=0,e=0;for(size_t i=0;i<np;++i){d+=(double)g0[i]*g[i];a+=(double)g0[i]*g0[i];b+=(double)g[i]*g[i];e+=((double)g0[i]-g[i])*((double)g0[i]-g[i]);}
      printf("%-10s loss %.6f cos %.7f rel %.3g\n",names[v],L,d/sqrt(a*b),sqrt(e/a));}
    bcir_ext_destroy(m);}
}
