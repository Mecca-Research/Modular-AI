/* train a few AMX-policy steps on a KDA/GDN-2/GQA/MLA hybrid and print an FNV-1a hash of the weights */
#include "bcir_mixer_ext.h"
#include "bcir_precision.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
int main(int argc,char**argv){
  bcir_ext_spec sp; memset(&sp,0,sizeof sp);
  sp.vocab=512; sp.width=256; sp.heads=4; sp.kvheads=4; sp.layers=4; sp.ff=512; sp.batch=2; sp.time=200;
  sp.rope_base=10000; sp.rms_eps=1e-5; sp.swa_window=64; sp.delta_chunk=64; sp.mla_dc=128; sp.mla_dr=16;
  sp.init_policy=BCIR_INIT_MUP_V1; sp.mup_d_base=256; sp.seed=7; sp.threads=argc>1?atoi(argv[1]):1;
  uint32_t mix[4]={BCIR_MIXER_GDN2,BCIR_MIXER_KDA,BCIR_MIXER_GQA,BCIR_MIXER_MLA};
  for(int l=0;l<4;++l){sp.layer_mixer[l]=mix[l];sp.layer_use_rope[l]=1;}
  bcir_prec_policy p; bcir_prec_policy_amx(&p); p.opt_kind=BCIR_OPT_FP32;
  if(argc>2) p.delta_core=atoi(argv[2]);
  bcir_ext_model*m=bcir_ext_create(&sp,&p); size_t N=sp.batch*sp.time*3; uint32_t*t=malloc(N*4),*g=malloc(N*4);
  uint64_t r=3; for(size_t i=0;i<N;i++){r=r*6364136223846793005ULL+1;t[i]=(r>>33)%sp.vocab;g[i]=(t[i]*7+1)%sp.vocab;}
  bcir_adamw_params o={3e-3,0.9,0.95,1e-8,0.01,1.0}; bcir_ext_step_metrics ev[3];
  bcir_ext_train_loop(m,t,g,NULL,NULL,3,&o,ev);
  const unsigned char*w=(const unsigned char*)bcir_ext_weights_ptr(m); size_t nb=bcir_ext_param_count(m)*4; uint64_t h=1469598103934665603ULL;
  for(size_t i=0;i<nb;i++){h^=w[i];h*=1099511628211ULL;}
  printf("threads=%u delta_core=%d loss %.9f %.9f %.9f weights_fnv=%016llx\n",sp.threads,p.delta_core,ev[0].loss,ev[1].loss,ev[2].loss,(unsigned long long)h);
}
