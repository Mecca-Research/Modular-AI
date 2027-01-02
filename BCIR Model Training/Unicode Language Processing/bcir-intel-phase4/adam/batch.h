/* Inserted after the v3 trainer's original four-lane optimizer task.
 * No change to clipping, bias correction, tied weights or tensor policy. */
typedef struct {
    adamw_fp32_job jobs[AMIX_MAX_TENSORS];
    size_t first[AMIX_MAX_TENSORS+1], count;
    unsigned wide;
} p4_batch;

static unsigned p4_mode;
int p4_select(unsigned mode) {
    if(mode > 2 || (mode == 2 && !__builtin_cpu_supports("avx512f"))) return -1;
    p4_mode=mode;
    return 0;
}

__attribute__((target("avx512f,fma")))
static void p4_wide(const adamw_fp32_job *j, size_t task) {
    size_t lo=task*4096, hi=lo+4096 < j->n ? lo+4096 : j->n;
    if ((hi-lo)%8) {
        adamw_fp32_task((void *)j,task);
        return;
    }
    __m512d b1=_mm512_set1_pd(j->b1), u=_mm512_set1_pd(1-j->b1);
    __m512d b2=_mm512_set1_pd(j->b2), v=_mm512_set1_pd(1-j->b2);
    __m512d s=_mm512_set1_pd(j->clip_scale), eps=_mm512_set1_pd(j->eps);
    __m512d lr=_mm512_set1_pd(j->lr*j->inv_bc1), inv=_mm512_set1_pd(j->inv_bc2);
    __m512d fac=_mm512_set1_pd(j->wd > 0 ? 1-j->lr*j->wd : 1);
    for (size_t i=lo; i<hi; i+=8) {
        __m512d g=_mm512_mul_pd(_mm512_cvtps_pd(_mm256_loadu_ps(j->g+i)),s);
        __m512d a=_mm512_fmadd_pd(b1,_mm512_cvtps_pd(_mm256_loadu_ps(j->m1+i)),_mm512_mul_pd(u,g));
        __m512d b=_mm512_fmadd_pd(b2,_mm512_cvtps_pd(_mm256_loadu_ps(j->m2+i)),
                                  _mm512_mul_pd(v,_mm512_mul_pd(g,g)));
        __m512d denom=_mm512_add_pd(_mm512_sqrt_pd(_mm512_mul_pd(b,inv)),eps);
        __m512d w=_mm512_cvtps_pd(_mm256_loadu_ps(j->w+i));
        __m512d y=_mm512_fnmadd_pd(lr,_mm512_div_pd(a,denom),_mm512_mul_pd(w,fac));
        _mm256_storeu_ps(j->m1+i,_mm512_cvtpd_ps(a));
        _mm256_storeu_ps(j->m2+i,_mm512_cvtpd_ps(b));
        _mm256_storeu_ps(j->w+i,_mm512_cvtpd_ps(y));
    }
}

static void p4_callback(void *ctx,size_t task) {
    p4_batch *b=ctx;
    size_t lo=0,hi=b->count;
    while (hi>lo+1) {
        size_t mid=lo+(hi-lo)/2;
        if (task<b->first[mid]) hi=mid;
        else lo=mid;
    }
    if (b->wide) p4_wide(b->jobs+lo, task-b->first[lo]);
    else adamw_fp32_task(b->jobs+lo, task-b->first[lo]);
}

/* Serial observer, called only at a completed forward/backward or
 * optimizer boundary. Capture exactly the mutable AdamW state. */
typedef struct {
    uint64_t step;
    double b1,b2;
    int valid;
} p4_meta;
static p4_meta saved[2];

int p4_state(amix_model *m, float *data, size_t size, int action) {
    if (!m || !data || m->spec.use_f16c_adamw || size/3 != m->n_params ||
        action<0 || action>3) return -1;
    size_t n=m->n_params;
    float *q[3]={m->weights,m->m1_f32,m->m2_f32};
    for (int t=0;t<3;t++) {
        if (action==0 || action==2) memcpy(data+t*n,q[t],n*sizeof(float));
        if (action==1) memcpy(q[t],data+t*n,n*sizeof(float));
        if (action==3 && memcmp(q[t],data+t*n,n*sizeof(float))) return t+1;
    }
    if (action==0 || action==2)
        saved[action/2]=(p4_meta){m->opt_step_n,m->b1_pow,m->b2_pow,m->dw_sq_valid};
    if (action==1) {
        m->opt_step_n=saved[0].step;
        m->b1_pow=saved[0].b1; m->b2_pow=saved[0].b2;
        m->dw_sq_valid=saved[0].valid;
        m->prepack_valid=0;
    }
    if (action==3 && (m->opt_step_n!=saved[1].step || m->b1_pow!=saved[1].b1 ||
        m->b2_pow!=saved[1].b2 || m->dw_sq_valid!=saved[1].valid)) return 4;
    return 0;
}
