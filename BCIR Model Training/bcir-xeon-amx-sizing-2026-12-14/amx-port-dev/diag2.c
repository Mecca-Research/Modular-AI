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
#include "bcir_precision.h"
int main(int argc,char**argv){
  FILE*f=fopen(argv[1],"rb"); fseek(f,0,SEEK_END); clen=ftell(f); rewind(f); corp=malloc(clen); if(fread(corp,1,clen,f)!=clen)return 2; fclose(f); ctrain=clen*9/10;
  bcir_ext_spec sp=mkspec(argv); size_t N=(size_t)sp.batch*sp.time;
  uint32_t*tok=malloc(N*4),*tgt=malloc(N*4); batch(sp.batch,sp.time,0,tok,tgt,0);
  const char*names[]={"ref","delta_fast","gemm_bf16","head_bf16","attn_bf16","ffn_exp","amx_all","ref_guardoff","gemm_attn_only","gemm_mlp_only"};
  float*g0=NULL; size_t np=0;
  for(int v=0;v<10;++v){
    bcir_prec_policy p; bcir_prec_policy_default(&p); p.opt_kind=BCIR_OPT_FP32;
    if(v==1)p.delta_core=1; if(v==2){p.attn_fwd_gemm=p.attn_bwd_gemm=p.mlp_fwd_gemm=p.mlp_bwd_gemm=BCIR_GEMM_BF16_NDT;}
    if(v==3)p.head_gemm=BCIR_GEMM_BF16_NDT; if(v==4)p.attn_core=1; if(v==5)p.ffn_core=1;
    if(v==6){bcir_prec_policy_amx(&p);p.opt_kind=BCIR_OPT_FP32;} if(v==7)p.fp64_guard_mode=0;
    if(v==8)p.attn_fwd_gemm=p.attn_bwd_gemm=BCIR_GEMM_BF16_NDT; if(v==9)p.mlp_fwd_gemm=p.mlp_bwd_gemm=BCIR_GEMM_BF16_NDT;
    bcir_ext_model*m=bcir_ext_create(&sp,&p); double L; uint64_t s;
    bcir_ext_loss_backward(m,tok,tgt,sp.time,0,&L,&s); np=bcir_ext_param_count(m);
    float*g=bcir_ext_grads_fp32_ptr(m);
    if(!g0){g0=malloc(np*4);memcpy(g0,g,np*4);printf("%-14s loss %.6f\n",names[v],L);}
    else{double d=0,a=0,b=0,e=0,mx=0;size_t im=0;for(size_t i=0;i<np;++i){double df=(double)g0[i]-g[i];d+=(double)g0[i]*g[i];a+=(double)g0[i]*g0[i];b+=(double)g[i]*g[i];e+=df*df;if(fabs(df)>mx){mx=fabs(df);im=i;}}
      printf("%-14s loss %.6f cos %.7f rel %.3g  maxdiff %.3g at %zu (ref %.3g)\n",names[v],L,d/sqrt(a*b),sqrt(e/a),mx,im,g0[im]);
      if(v==2||v==7){size_t nt=bcir_ext_tensor_count(m);for(size_t t=0;t<nt;++t){bcir_ext_tensor_info ti;bcir_ext_tensor_info_at(m,t,&ti);double ee=0,aa=0;size_t n=ti.rows*ti.cols;for(size_t i=ti.offset;i<ti.offset+n;++i){double df=(double)g0[i]-g[i];ee+=df*df;aa+=(double)g0[i]*g0[i];}
        if(sqrt(ee/(aa+1e-300))>0.05) printf("      L%d %-16s n=%zu rel %.3g |g|=%.3g\n",ti.layer,ti.name,n,sqrt(ee/(aa+1e-300)),sqrt(aa));}}}
    bcir_ext_destroy(m);}
  return 0;
}
