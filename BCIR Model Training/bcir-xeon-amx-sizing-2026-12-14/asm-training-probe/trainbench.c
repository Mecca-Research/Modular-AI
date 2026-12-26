#include "bcir_decoder_train.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
static double now(){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
static void*al(size_t b){void*p=aligned_alloc(64,(b+63)/64*64); if(!p){perror("alloc");exit(1);} memset(p,0,(b+63)/64*64); return p;}
int main(int argc,char**argv){
  if(argc<10){fprintf(stderr,"usage: width layers heads ff batch time steps contract threads\n");return 1;}
  bcir_decoder_spec sp={8192,atoi(argv[1]),atoi(argv[3]),atoi(argv[3]),atoi(argv[2]),atoi(argv[4]),atoi(argv[5]),atoi(argv[6]),0,10000.0,1e-5};
  int steps=atoi(argv[7]); unsigned contract=strtoul(argv[8],0,0); unsigned T=atoi(argv[9]);
  bcir_decoder_plan pl; if(bcir_decoder_make_plan(&sp,&pl)){fprintf(stderr,"plan refused\n");return 1;}
  size_t P=pl.parameters; bcir_decoder_state s; memset(&s,0,sizeof s); s.plan=pl;
  s.weights=al(P*4); s.gradients=al(P*4); s.moment1=al(P*4); s.moment2=al(P*4);
  s.activations=al(pl.activations*4); s.scratch=al(pl.scratch*4);
  s.weight_capacity=s.gradient_capacity=s.moment1_capacity=s.moment2_capacity=P;
  s.activation_capacity=pl.activations; s.scratch_capacity=pl.scratch;
  srand(1); for(size_t i=0;i<P;i++) s.weights[i]=((float)rand()/RAND_MAX-0.5f)*0.04f;
  /* norm gains to 1: approximate by setting all small; trainer accepts any finite weights */
  s.beta1_power=1.0; s.beta2_power=1.0;
  size_t psz=bcir_tensor_pool_size(T); void*pm=al(psz); s.pool=bcir_tensor_pool_init(pm,psz,T);
  s.contract=contract;
  size_t ws=bcir_decoder_workspace_need(&pl,contract,T); if(ws&&ws!=(size_t)-1){s.workspace=al(ws); s.workspace_bytes=ws;}
  size_t n=(size_t)sp.batch*sp.time; uint32_t*tok=malloc(n*4*(steps+1)),*tgt=malloc(n*4*(steps+1));
  for(size_t i=0;i<n*(steps+1);i++){tok[i]=rand()%8192; tgt[i]=rand()%8192;}
  bcir_decoder_adamw opt={3e-4,0.9,0.95,1e-8,0.1,1.0}; bcir_decoder_event ev[64]; size_t done=0;
  int rc=bcir_decoder_run(&s,&opt,tok,tgt,n,NULL,1,ev,64,&done); if(rc){fprintf(stderr,"warmup rc=%d\n",rc);return 1;}
  double t=now(); rc=bcir_decoder_run(&s,&opt,tok+n,tgt+n,n*steps,NULL,steps,ev,64,&done); t=now()-t;
  double gb=(P*16.0+pl.activations*4.0+pl.scratch*4.0+ws)/1073741824.0;
  printf("params=%.2fM width=%s L=%s ff=%s B*T=%zu contract=0x%x T=%u rc=%d steps=%zu  %.3f s/step  %.1f tok/s  6N-GFLOP/s=%.1f  mem=%.2f GiB  loss=%.3f\n",
    P/1e6,argv[1],argv[2],argv[4],n,contract,T,rc,done,t/steps,n*steps/t,6.0*P*n*steps/t/1e9,gb,ev[done?done-1:0].loss);
  return 0;}
