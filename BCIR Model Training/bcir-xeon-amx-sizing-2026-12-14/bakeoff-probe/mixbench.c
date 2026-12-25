#include "bcir_17p_engine.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
/* usage: d layers heads ff pattern(g=GDN2,m=MLA,i=LinOSS-IM) ffn(0 moe,2 dense) seq steps threads */
int main(int c,char**v){
  if(c<10){fprintf(stderr,"usage\n");return 1;}
  bcir_17p_spec_t s; memset(&s,0,sizeof s);
  s.d=atoi(v[1]); s.layers=atoi(v[2]); s.heads=atoi(v[3]); s.ff_shared=atoi(v[4]);
  s.mla_dc=s.d/2; s.mla_dr=32; s.gate_rank=64; s.ff_exp=s.ff_shared/4; s.n_experts=8; s.top_k=2;
  s.aoe_d_low=64; s.vocab=8192; s.ffn_type=atoi(v[6]); s.mtp_heads=1; s.seed=101; s.threads=atoi(v[9]);
  const char*p=v[5]; size_t pl=strlen(p);
  for(uint32_t l=0;l<s.layers;l++){char ch=p[l%pl]; s.layer_types[l]= ch=='g'?BCIR_17P_LAYER_GDN2: ch=='m'?BCIR_17P_LAYER_MLA: BCIR_17P_LAYER_LINOSS_IM;}
  bcir_17p_model_t*m=bcir_17p_model_create(&s,1,NULL); if(!m){fprintf(stderr,"create failed\n");return 1;}
  bcir_17p_stats_t st; bcir_17p_model_get_stats(m,&st);
  uint32_t T=atoi(v[7]); int steps=atoi(v[8]);
  uint32_t*tok=malloc(4*(T+1)); srand(1);
  bcir_17p_train_policy_t pol; memset(&pol,0,sizeof pol); pol.lr=3e-4; pol.weight_decay=0.1; pol.grad_clip=1.0; pol.mtp_loss_weight=0.3; pol.philox_key[0]=1;
  double tot=0,ms=0; bcir_17p_step_report_t r;
  for(int i=0;i<=steps;i++){ for(uint32_t j=0;j<=T;j++) tok[j]=rand()%8192; pol.step_index=i;
    int rc=bcir_17p_train_step(m,tok,tok+1,T,&pol,&r); if(rc){fprintf(stderr,"step rc=%d\n",rc);return 1;}
    if(i>0){tot+=T; ms+=r.wall_ms;} }
  printf("pattern=%s ffn=%s d=%u L=%u total=%.2fM active_k2=%.2fM T=%u thr=%u  %.1f tok/s  %.0f ms/step  rss=%.0f MiB loss=%.3f\n",
    p, s.ffn_type?"dense":"moe", s.d,s.layers, st.total_params/1e6, st.active_params_k2/1e6, T, s.threads, tot/(ms/1e3), ms/steps, r.peak_rss_mib, r.loss);
  return 0;}
