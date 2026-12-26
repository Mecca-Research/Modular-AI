/* parity.c -- bake-off Stage 0 gate: the MIXER-EXT GQA arm (AMX policy) against bcir_decoder_train
 * on the same weights, the same data in the same order and the same AdamW recipe.
 *
 * usage: parity TOKENS.bin width layers heads kvheads ff batch time steps lr_peak wd threads guard
 *              contract [seed] [eval_every]
 *   TOKENS.bin: uint16 LE token ids (vocab 8192). Training windows are read in file order from the
 *   start; held-out windows are the last 64 windows of the file, never trained on.
 *   guard: the AMX policy's fp64_guard_mode (0 off, 1 its default). contract: the dense trainer's.
 *
 * The ext model is created with its own init (RESIDUAL_SCALED, seed) and its weights are copied into
 * the dense trainer's layout tensor by tensor, so both start from the same bits. Schedule: 2% warmup,
 * cosine to 10% of the peak, the plan's recipe. Weight decay is applied by both engines except that
 * the ext engine skips RMSNorm gains (the dense trainer decays every weight), so wd>0 is a recipe
 * difference, not an engine one; the gate itself uses wd=0. */
#include "bcir_mixer_ext.h"
#include "bcir_decoder_train.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static double now(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec+t.tv_nsec*1e-9;}
static void *al(size_t b){size_t r=(b+63)/64*64; void*p=aligned_alloc(64,r?r:64); if(!p){perror("alloc");exit(1);} memset(p,0,r?r:64); return p;}

int main(int argc,char**argv){
  if(argc<15){fprintf(stderr,"usage: parity TOKENS.bin width layers heads kvheads ff batch time steps lr wd threads guard contract [seed] [eval_every]\n");return 1;}
  const char*path=argv[1];
  uint32_t W=atoi(argv[2]),L=atoi(argv[3]),H=atoi(argv[4]),KH=atoi(argv[5]),FF=atoi(argv[6]),B=atoi(argv[7]),T=atoi(argv[8]);
  size_t steps=strtoul(argv[9],0,10); double lr=atof(argv[10]),wd=atof(argv[11]); unsigned th=atoi(argv[12]);
  int guard=atoi(argv[13]); unsigned contract=strtoul(argv[14],0,0);
  uint64_t seed=argc>15?strtoull(argv[15],0,0):101; size_t evev=argc>16?strtoul(argv[16],0,10):100;
  const uint32_t V=8192;

  /* tokens */
  FILE*f=fopen(path,"rb"); if(!f){perror(path);return 1;}
  fseek(f,0,SEEK_END); long fb=ftell(f); fseek(f,0,SEEK_SET);
  size_t ntok=(size_t)fb/2; uint16_t*raw=malloc(ntok*2); if(fread(raw,2,ntok,f)!=ntok){fprintf(stderr,"short read\n");return 1;} fclose(f);
  size_t win=T+1, nwin=ntok/win, held=64; size_t need=steps*B+1;
  if(nwin<need+held){fprintf(stderr,"need %zu windows, have %zu\n",need+held,nwin);return 1;}
  size_t N=(size_t)B*T;
  uint32_t*tok=malloc(N*4*(steps+1)),*tgt=malloc(N*4*(steps+1));
  for(size_t w=0;w<(steps+1)*B;w++) for(uint32_t t=0;t<T;t++){ tok[w*T+t]=raw[w*win+t]; tgt[w*T+t]=raw[w*win+t+1]; }
  size_t hb=held/B; uint32_t*htok=malloc(N*4*hb),*htgt=malloc(N*4*hb);
  for(size_t w=0;w<held;w++){ size_t s=(nwin-held+w)*win; for(uint32_t t=0;t<T;t++){ htok[w*T+t]=raw[s+t]; htgt[w*T+t]=raw[s+t+1]; } }
  for(size_t i=0;i<N*(steps+1);i++) if(tok[i]>=V||tgt[i]>=V){fprintf(stderr,"token out of range\n");return 1;}

  /* schedule: step 0 is the shared warm-up step at the first rate */
  double*rates=malloc(sizeof(double)*(steps+1)); size_t wu=(size_t)ceil(0.02*steps); if(!wu) wu=1;
  for(size_t s=0;s<=steps;s++){ size_t k=s; double r;
    if(k<wu) r=lr*(double)(k+1)/(double)wu;
    else { double p=(double)(k-wu)/(double)(steps>wu?steps-wu:1); if(p>1)p=1; r=lr*(0.1+0.9*0.5*(1+cos(3.14159265358979323846*p))); }
    rates[s]=r; }

  /* ext model */
  bcir_ext_spec sp; memset(&sp,0,sizeof sp);
  sp.vocab=V; sp.width=W; sp.heads=H; sp.kvheads=KH; sp.layers=L; sp.ff=FF; sp.batch=B; sp.time=T; sp.tied=0;
  sp.rope_base=10000.0; sp.rms_eps=1e-5; sp.init_policy=BCIR_INIT_RESIDUAL_SCALED; sp.mup_d_base=0; sp.seed=seed; sp.threads=th;
  sp.delta_chunk=64; sp.swa_window=128;
  for(uint32_t l=0;l<L;l++){ sp.layer_mixer[l]=BCIR_MIXER_GQA; sp.layer_use_rope[l]=1; }
  bcir_prec_policy pol; bcir_prec_policy_amx(&pol); pol.opt_kind=BCIR_OPT_FP32; if(guard>=0) pol.fp64_guard_mode=guard;
  bcir_ext_model*m=bcir_ext_create(&sp,&pol); if(!m){fprintf(stderr,"ext create refused\n");return 1;}
  size_t P=bcir_ext_param_count(m); float*ew=bcir_ext_weights_ptr(m);

  /* dense state */
  bcir_decoder_spec ds={V,W,H,KH,L,FF,B,T,0,10000.0,1e-5};
  bcir_decoder_plan pl; if(bcir_decoder_make_plan(&ds,&pl)){fprintf(stderr,"dense plan refused\n");return 1;}
  if(pl.parameters!=P){fprintf(stderr,"param count differs: ext %zu dense %zu\n",P,pl.parameters);return 1;}
  bcir_decoder_state s; memset(&s,0,sizeof s); s.plan=pl;
  s.weights=al(P*4); s.gradients=al(P*4); s.moment1=al(P*4); s.moment2=al(P*4);
  s.activations=al(pl.activations*4); s.scratch=al(pl.scratch*4);
  s.weight_capacity=s.gradient_capacity=s.moment1_capacity=s.moment2_capacity=P;
  s.activation_capacity=pl.activations; s.scratch_capacity=pl.scratch; s.beta1_power=1.0; s.beta2_power=1.0;
  size_t psz=bcir_tensor_pool_size(th); void*pm=al(psz); s.pool=bcir_tensor_pool_init(pm,psz,th); s.contract=contract;
  size_t ws=bcir_decoder_workspace_need(&pl,contract,th); if(ws&&ws!=(size_t)-1){s.workspace=al(ws); s.workspace_bytes=ws;}

  /* copy ext -> dense, by name */
  size_t d=W,k=(size_t)KH*(W/H),fff=FF,lp=2*d+2*d*d+2*d*k+3*d*fff;
  size_t nt=bcir_ext_tensor_count(m), copied=0;
  for(size_t i=0;i<nt;i++){ bcir_ext_tensor_info ti; bcir_ext_tensor_info_at(m,i,&ti); size_t n=ti.rows*ti.cols, off=SIZE_MAX;
    if(!strcmp(ti.name,"embed")) off=0;
    else if(!strcmp(ti.name,"final_norm")) off=V*d+L*lp;
    else if(!strcmp(ti.name,"lm_head")) off=V*d+L*lp+d;
    else { unsigned l; char nm[40]; if(sscanf(ti.name,"L%u.%39s",&l,nm)==2){ size_t b=V*d+l*lp;
        if(!strcmp(nm,"norm1")) off=b; else if(!strcmp(nm,"wq")) off=b+d; else if(!strcmp(nm,"wk")) off=b+d+d*d;
        else if(!strcmp(nm,"wv")) off=b+d+d*d+k*d; else if(!strcmp(nm,"wo")) off=b+d+d*d+2*k*d;
        else if(!strcmp(nm,"norm2")) off=b+d+2*d*d+2*k*d; else if(!strcmp(nm,"wgate")) off=b+2*d+2*d*d+2*k*d;
        else if(!strcmp(nm,"wup")) off=b+2*d+2*d*d+2*k*d+fff*d; else if(!strcmp(nm,"wdown")) off=b+2*d+2*d*d+2*k*d+2*fff*d; } }
    if(off==SIZE_MAX){fprintf(stderr,"unmapped tensor %s\n",ti.name);return 1;}
    memcpy(s.weights+off,ew+ti.offset,n*4); copied+=n; }
  if(copied!=P){fprintf(stderr,"copied %zu of %zu\n",copied,P);return 1;}

  bcir_adamw_params eo={lr,0.9,0.95,1e-8,wd,1.0}; bcir_decoder_adamw dop={lr,0.9,0.95,1e-8,wd,1.0};
  printf("# parity: params=%.3fM W=%u L=%u H=%u KH=%u FF=%u BxT=%ux%u steps=%zu lr=%g wd=%g threads=%u guard=%d contract=0x%x seed=%llu windows=%zu held=%zu\n",
    P/1e6,W,L,H,KH,FF,B,T,steps,lr,wd,th,guard,contract,(unsigned long long)seed,nwin,held);

  /* step-0 check: same loss on the same batch before any update */
  double l_ext=0,l_den=0; uint64_t sup=0; bcir_ext_eval_result er;
  bcir_ext_evaluate(m,htok,htgt,hb,T,&er); bcir_decoder_loss_backward(&s,htok,htgt,N,0,&l_den);
  printf("init held-out CE (first batch only for dense): ext=%.6f\n",er.ce);
  bcir_ext_loss_backward(m,tok,tgt,T,0,&l_ext,&sup); bcir_decoder_loss_backward(&s,tok,tgt,N,0,&l_den);
  printf("step0 loss: ext=%.7f dense=%.7f diff=%.2e\n",l_ext,l_den,l_ext-l_den);

  bcir_ext_step_metrics*ee=calloc(steps+1,sizeof*ee); bcir_decoder_event*de=calloc(steps+1,sizeof*de);
  double te=0,td=0; size_t done=0;
  printf("%6s %10s %10s %9s %11s %11s %9s\n","step","ext_trn","den_trn","d_trn","ext_held","den_held","d_held");
  for(size_t s0=0;s0<=steps;){
    size_t s1 = s0==0 ? 1 : (s0+evev>steps+1 ? steps+1 : s0+evev); size_t c=s1-s0;
    double t0=now(); int rc=bcir_ext_train_loop(m,tok+s0*N,tgt+s0*N,NULL,rates+s0,c,&eo,ee+s0); double t1=now();
    if(rc){fprintf(stderr,"ext rc=%d at %zu\n",rc,s0);return 1;}
    rc=bcir_decoder_run(&s,&dop,tok+s0*N,tgt+s0*N,N*c,rates+s0,c,de+s0,c,&done); double t2=now();
    if(rc||done!=c){fprintf(stderr,"dense rc=%d done=%zu at %zu\n",rc,done,s0);return 1;}
    if(s0>0){ te+=t1-t0; td+=t2-t1; }
    s0=s1;
    /* held-out CE */
    bcir_ext_evaluate(m,htok,htgt,hb,T,&er);
    double dh=0; for(size_t b=0;b<hb;b++){ double lb; bcir_decoder_loss_backward(&s,htok+b*N,htgt+b*N,N,0,&lb); dh+=lb; } dh/=hb;
    double a=0,bb=0; size_t w0=s0>20?s0-20:0; for(size_t i=w0;i<s0;i++){a+=ee[i].loss;bb+=de[i].loss;} a/=(s0-w0); bb/=(s0-w0);
    printf("%6zu %10.5f %10.5f %+9.5f %11.6f %11.6f %+9.6f\n",s0-1,a,bb,a-bb,er.ce,dh,er.ce-dh);
    fflush(stdout);
  }
  double a=0,bb=0; size_t n50=steps<50?steps:50; for(size_t i=steps+1-n50;i<=steps;i++){a+=ee[i].loss;bb+=de[i].loss;}
  printf("last50 train loss: ext=%.6f dense=%.6f diff=%+.6f\n",a/n50,bb/n50,(a-bb)/n50);
  printf("speed (steps 1..%zu): ext %.1f tok/s (%.2f s), dense %.1f tok/s (%.2f s), ext/dense=%.3f\n",steps,N*steps/te,te,N*steps/td,td,td/te);
  bcir_ext_destroy(m); return 0;
}
