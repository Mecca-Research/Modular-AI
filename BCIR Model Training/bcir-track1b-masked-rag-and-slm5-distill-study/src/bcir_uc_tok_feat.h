/*===- bcir_uc_tok_feat.h - Shared UC-8b Per-Token Feature LUT Layout -----===
 * Compact 32-byte-per-token deterministic feature row computed directly from
 * BCIR's compiled UC-8b Unicode 17 engine (bcir_uc_lookup, bcir_uc_field on
 * records.der, bcir_uc_apply BCIR_UC_KEY & BCIR_UC_INTERNAL).
 *
 * Strictly causal: every field depends ONLY on the token's own decoded UTF-8
 * scalars, never on surrounding or future tokens.
 *===------------------------------------------------------------------------===*/
#ifndef BCIR_UC_TOK_FEAT_H
#define BCIR_UC_TOK_FEAT_H

#include <stdint.h>

#define BCIR_UC_FEAT_MAGIC 0x31464355u /* "UCF1" */
#define BCIR_UC_FEAT_VOCAB 8192u

/* Categorical cardinalities (used identically by FeatureEmbedding & aux head) */
#define UC_N_GC     31u  /* 0..29 UCD General_Category + 30 fallback/special */
#define UC_N_SCRIPT 16u  /* Latn, Zyyy, Zinh, Grek, Cyrl, Arab, Hebr, Deva, Han, Hira/Kana, Hang, Other, MIXED, Special, Fallback, Pad */
#define UC_N_WB     20u  /* UAX #29 Word_Break (0..18 + 19 fallback) */
#define UC_N_GB     15u  /* UAX #29 Grapheme_Cluster_Break (0..13 + 14 fallback) */
#define UC_N_IDNA    6u  /* UTS #46 IDNA status (0..4 + 5 fallback) */
#define UC_N_NLEN    8u  /* Scalar count bucket (0..7) */
#define UC_N_PROPS  12u  /* Binary UCD property vector */
#define UC_N_UCA_BKT 64u /* Coarse UCA level-1 primary equivalence bucket for SLM-7 aux head */

/* flags_byte bit layout */
#define UC_F_CLAUSE_PUNCT  (1u << 0)
#define UC_F_ALNUM_WORD    (1u << 1)
#define UC_F_LEADING_WS    (1u << 2)
#define UC_F_MULTI_SCRIPT  (1u << 3)
#define UC_F_NON_ASCII     (1u << 4)
#define UC_F_CONF_MAPPED   (1u << 5)
#define UC_F_DIACRITIC     (1u << 6)
#define UC_F_IN_DER_LATIN  (1u << 7)

typedef struct {
    uint8_t  gc;               /* UCD General Category (0..30) */
    uint8_t  script;           /* Script bucket (0..15) */
    uint8_t  wb_first;         /* UAX #29 Word_Break of first scalar */
    uint8_t  wb_last;          /* UAX #29 Word_Break of last scalar (causal span check) */
    uint8_t  gb_first;         /* UAX #29 Grapheme_Cluster_Break of first scalar */
    uint8_t  idna_worst;       /* Worst UTS #46 IDNA status across token scalars */
    uint8_t  n_scalars_bkt;    /* Bucketed scalar count (0..7) */
    uint8_t  flags;            /* UC_F_* bitfield */
    uint16_t prop_bits;        /* 12 UCD binary properties */
    uint16_t uca_bucket;       /* 0..63 deterministic UCA primary bucket (for SLM-7 aux head) */
    uint32_t uca_l1_code;      /* 24-bit deterministic hash of UTS #10 Level-1 primary weights */
    uint32_t skel_l1_code;     /* 24-bit deterministic hash of UTS #39 skeleton -> UCA Level-1 weights */
    uint32_t lead_cp;          /* Lead semantic code point (0 for specials/fallback) */
    uint32_t lead_conf_rep;    /* Lead UTS #39 confusable representative code point */
    /* partial_utf8: bits 0..7=b0, 8..15=b1, 16..23=b2, 24..27=len (0..3).
     * Nonzero for any incomplete UTF-8 token (raw bytes >=0x80 and partial BPE merges
     * such as E2 88), preserved unshuffled on the shuffled LUT so live fallback matches. */
    uint32_t partial_utf8;
} bcir_uc_tok_feat;

_Static_assert(sizeof(bcir_uc_tok_feat) == 32u, "bcir_uc_tok_feat must be exactly 32 bytes");

typedef struct {
    uint32_t magic;
    uint32_t vocab_size;
    uint8_t  generation_sha256[32];
    uint8_t  records_sha256[32];
    uint8_t  tokenizer_sha256[32];
    uint32_t shuffled; /* 0 = true UC-8b features, 1 = seeded shuffled control */
    uint32_t shuffle_seed;
} bcir_uc_feat_header;

#endif /* BCIR_UC_TOK_FEAT_H */
