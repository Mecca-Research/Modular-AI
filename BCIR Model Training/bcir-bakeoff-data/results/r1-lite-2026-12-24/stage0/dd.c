/* dd.c -- noise floor for the Stage 0 gate: bcir_decoder_train against itself from weights that
 * differ by one ulp in a single element (or with mode 1, the FP32 contract 0x0C on the second copy).
 * usage: dd TOKENS.bin width layers heads kvheads ff batch time steps lr wd threads contract seed eval_every mode
 * Init and data exactly as parity.c (ext init copied), so the numbers line up with its runs. */
#include "bcir_mixer_ext.h"
#include "bcir_decoder_train.h"
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static void *al(size_t b){size_t r=(b+63)/64*64; void*p=aligned_alloc(64,r?r:64); if(!p){perror("alloc");exit(1);} memset(p,0,r?r:64); return p;}
static void mk(bcir_decoder_state*s,const bcir_decoder_plan*pl,unsigned th,unsigned contract){
  size_t P=pl->parameters; memset(s,0,sizeof*s); s->plan=*pl;
  s->weights=al(P*4); s->gradients=al(P*4); s->moment1=al(P*4); s->moment2=al(P*4);
  s->activations=al(pl->activations*4); s->scratch=al(pl->scratch*4);
  s->weight_capacity=s->gradient_capacity=s->moment1_capacity=s->moment2_capacity=P;
  s->activation_capacity=pl->activations; s->scratch_capacity=pl->scratch; s->beta1_power=1.0; s->beta2_power=1.0;
  size_t psz=bcir_tensor_pool_size(th); void*pm=al(psz); s->pool=bcir_tensor_pool_init(pm,psz,th); s->contract=contract;
  size_t ws=bcir_decoder_workspace_need(pl,contract,th); if(ws&&ws!=(size_t)-1){s->workspace=al(ws); s->workspace_bytes=ws;}
}
int main(int argc,char**argv){
  if(argc<17){fprintf(stderr,"usage\n");return 1;}
  uint32_t W=atoi(argv[2]),L=atoi(argv[3]),H=atoi(argv[4]),KH=atoi(argv[5]),FF=atoi(argv[6]),B=atoi(argv[7]),T=atoi(argv[8]);
  size_t steps=strtoul(argv[9],0,10); double lr=atof(argv[10]),wd=atof(argv[11]); unsigned th=atoi(argv[12]);
  unsigned contract=strtoul(argv[13],0,0); uint64_t seed=strtoull(argv[14],0,0); size_t evev=strtoul(argv[15],0,10); int mode=atoi(argv[16]);
  const uint32_t V=8192;
  FILE*f=fopen(argv[1],"rb"); fseek(f,0,SEEK_END); long fb=ftell(f); fseek(f,0,SEEK_SET);
  size_t ntok=fb/2; uint16_t*raw=malloc(ntok*2); if(fread(raw,2,ntok,f)!=ntok) return 1; fclose(f);
  size_t win=T+1,nwin=ntok/win,held=64,N=(size_t)B*T,hb=held/B;
  uint32_t*tok=malloc(N*4*(steps+1)),*tgt=malloc(N*4*(steps+1)),*htok=malloc(N*4*hb),*htgt=malloc(N*4*hb);
  for(size_t w=0;w<(steps+1)*B;w++) for(uint32_t t=0;t<T;t++){tok[w*T+t]=raw[w*win+t];tgt[w*T+t]=raw[w*win+t+1];}
  for(size_t w=0;w<held;w++){size_t s=(nwin-held+w)*win; for(uint32_t t=0;t<T;t++){htok[w*T+t]=raw[s+t];htgt[w*T+t]=raw[s+t+1];}}
  double*rates=malloc(sizeof(double)*(steps+1)); size_t wu=(size_t)ceil(0.02*steps); if(!wu)wu=1;
  for(size_t s=0;s<=steps;s++){double r; if(s<wu) r=lr*(double)(s+1)/wu; else {double p=(double)(s-wu)/(double)(steps-wu); if(p>1)p=1; r=lr*(0.1+0.9*0.5*(1+cos(3.14159265358979323846*p)));} rates[s]=r;}
  bcir_ext_spec sp; memset(&sp,0,sizeof sp);
  sp.vocab=V; sp.width=W; sp.heads=H; sp.kvheads=KH; sp.layers=L; sp.ff=FF; sp.batch=B; sp.time=T;
  sp.rope_base=10000.0; sp.rms_eps=1e-5; sp.init_policy=BCIR_INIT_RESIDUAL_SCALED; sp.seed=seed; sp.threads=1; sp.delta_chunk=64;
  for(uint32_t l=0;l<L;l++){sp.layer_mixer[l]=BCIR_MIXER_GQA; sp.layer_use_rope[l]=1;}
  bcir_prec_policy pol; bcir_prec_policy_default(&pol); bcir_ext_model*m=bcir_ext_create(&sp,&pol); if(!m) return 1;
  float*ew=bcir_ext_weights_ptr(m);
  bcir_decoder_spec ds={V,W,H,KH,L,FF,B,T,0,10000.0,1e-5}; bcir_decoder_plan pl; if(bcir_decoder_make_plan(&ds,&pl)) return 1;
  size_t d=W,k=(size_t)KH*(W/H),lp=2*d+2*d*d+2*d*k+3*d*FF;
  bcir_decoder_state a,b; mk(&a,&pl,th,contract); mk(&b,&pl,th,mode==1?0x0Cu:contract);
  size_t nt=bcir_ext_tensor_count(m);
  for(size_t i=0;i<nt;i++){bcir_ext_tensor_info ti; bcir_ext_tensor_info_at(m,i,&ti); size_t n=ti.rows*ti.cols,off=SIZE_MAX;
    if(!strcmp(ti.name,"embed")) off=0; else if(!strcmp(ti.name,"final_norm")) off=V*d+L*lp; else if(!strcmp(ti.name,"lm_head")) off=V*d+L*lp+d;
    else {unsigned l; char nm[40]; if(sscanf(ti.name,"L%u.%39s",&l,nm)==2){size_t bb=V*d+l*lp;
      if(!strcmp(nm,"norm1")) off=bb; else if(!strcmp(nm,"wq")) off=bb+d; else if(!strcmp(nm,"wk")) off=bb+d+d*d; else if(!strcmp(nm,"wv")) off=bb+d+d*d+k*d;
      else if(!strcmp(nm,"wo")) off=bb+d+d*d+2*k*d; else if(!strcmp(nm,"norm2")) off=bb+d+2*d*d+2*k*d; else if(!strcmp(nm,"wgate")) off=bb+2*d+2*d*d+2*k*d;
      else if(!strcmp(nm,"wup")) off=bb+2*d+2*d*d+2*k*d+FF*d; else if(!strcmp(nm,"wdown")) off=bb+2*d+2*d*d+2*k*d+2*FF*d;}}
    memcpy(a.weights+off,ew+ti.offset,n*4); memcpy(b.weights+off,ew+ti.offset,n*4);}
  if(mode==0){ size_t i=V*d+d+5; b.weights[i]=nextafterf(b.weights[i],1.0f); } /* one ulp in one L0.wq element */
  bcir_decoder_adamw op={lr,0.9,0.95,1e-8,wd,1.0};
  bcir_decoder_event*ea=calloc(steps+1,sizeof*ea),*eb=calloc(steps+1,sizeof*eb); size_t done;
  printf("# dd mode=%d (0: one-ulp perturbation, 1: second copy FP32 contract) contract=0x%x\n",mode,contract);
  for(size_t s0=0;s0<=steps;){ size_t s1=s0==0?1:(s0+evev>steps+1?steps+1:s0+evev),c=s1-s0;
    if(bcir_decoder_run(&a,&op,tok+s0*N,tgt+s0*N,N*c,rates+s0,c,ea+s0,c,&done)||done!=c) return 2;
    if(bcir_decoder_run(&b,&op,tok+s0*N,tgt+s0*N,N*c,rates+s0,c,eb+s0,c,&done)||done!=c) return 3;
    s0=s1; double ha=0,hbv=0; for(size_t q=0;q<hb;q++){double x; bcir_decoder_loss_backward(&a,htok+q*N,htgt+q*N,N,0,&x); ha+=x; bcir_decoder_loss_backward(&b,htok+q*N,htgt+q*N,N,0,&x); hbv+=x;}
    ha/=hb; hbv/=hb; double sa=0,sb=0; size_t w0=s0>20?s0-20:0; for(size_t i=w0;i<s0;i++){sa+=ea[i].loss;sb+=eb[i].loss;}
    printf("%6zu %10.5f %10.5f %+9.5f %11.6f %11.6f %+9.6f\n",s0-1,sa/(s0-w0),sb/(s0-w0),(sa-sb)/(s0-w0),ha,hbv,ha-hbv); fflush(stdout);}
  double sa=0,sb=0; for(size_t i=steps-49;i<=steps;i++){sa+=ea[i].loss;sb+=eb[i].loss;}
  printf("last50 train loss: a=%.6f b=%.6f diff=%+.6f\n",sa/50,sb/50,(sa-sb)/50); return 0; }
