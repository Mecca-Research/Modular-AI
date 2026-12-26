import json,glob,statistics as st,sys
D='/home/claude/ladder/a6/R1/lr0.0005/'
K=[('kv1','kv1_T256'),('kv2','kv2_T256'),('kv4','kv4_T256'),('mq16','mqar16_T256'),('vswap','value_swap_T256'),('qchg','query_change_T256'),('ord','ordered_T256'),('kv1@1k','kv1_T1024'),('pk1k','passkey_T1024'),('ord512','ordered_T512')]
arms=sys.argv[1:] or ['A6','A6WT','A6WP','MWMG','M31']
print('arm n '+' '.join(k for k,_ in K)+' tok/s')
for a in arms:
    rs=[json.load(open(f)) for f in sorted([f for f in glob.glob(D+a+'_s*.json') if 'layout' not in f])]
    if not rs: continue
    row=[]
    for _,k in K:
        v=[r['eval'][k]['acc']*100 for r in rs if k in r['eval']]
        row.append(f"{st.mean(v):.1f}" + (f"±{st.stdev(v):.1f}" if len(v)>1 else '') if v else '-')
    print(a,len(rs),' '.join(row), round(st.mean(r['train_tok_s'] for r in rs)))
