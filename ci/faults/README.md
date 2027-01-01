# Coding and Unicode fault cases

Run these from an assembled BCIR lab checkout. See [CI instructions](../README.md).


```bash
# one table, all of its faults
python3 tools/testing/red_sweep.py --faults ../data/ci/faults/training-langref.json

# just the faults about one check
python3 tools/testing/red_sweep.py --faults ../data/ci/faults/training-database.json --only S18

# and a machine-readable record of what fired
python3 tools/testing/red_sweep.py --faults ... --json-out build/red/database.json
```

| Table | Gate | Faults |
|---|---|---|
| `unicode-native.json` | `training/tools/unicode/verify_native.py --probe` after `python3 training/tools/unicode/native_build.py` | Rebuild C and C++ for each mutation of field selection, composition, grapheme breaks, folding, split CRLF handling, merge rank and pair ties. Reuse only the immutable input data. |
| `training-lookup-legality.json` | `training/tools/unicode/verify_unicode.py --group legality` | six SLM-2 refusal rules, protected masks and revocation |
| `training-lookup-pricing.json` | `training/tools/unicode/verify_unicode.py --group pricing` | Q8 crossover, hot factors, per-shard rounding and second pass |
| `training-lookup-fusion.json` | `training/tools/unicode/verify_unicode.py --group fusion` | SLM-3 masks, base offsets, ties, fanout, sum identity, independent parity and live revocation |
| `training-lookup-envelope.json` | `training/tools/unicode/verify_unicode.py --group envelope` | SLM-4 input pins, candidate legality, ranking and typed BER replay |
| `training-lookup-projection.json` | `training/tools/unicode/verify_unicode.py --group projection` | SLM-5 frozen head identity, runtime file inventory and model-free lookup |
| `training-unicode-greek.json` | `verify_unicode.py --group greek` | Greek count, ordinal and tokenizer generation |
| `training-unicode-documents.json` | `verify_unicode.py --group documents` | passage support, ambiguity, quoted terms, grants and byte spans |
| `training-unicode-cyrillic.json` | `verify_unicode.py --group cyrillic` | block ordinal, gap, inherited mark, tokenizer pin and compatibility type |
| `training-unicode-cyrillic-notices.json` | `verify_unicode.py --group cyrillic-notices` | literal script identity, negation and byte offsets |
| `training-unicode-armenian.json` | `verify_unicode.py --group armenian` | wire ordinal, assigned count, full ligature casing and script extensions |
| `training-unicode-georgian.json` | `verify_unicode.py --group georgian` | wire ordinal, gaps, shared punctuation, title and historic case partners |
| `training-unicode-armenian-georgian-notices.json` | `verify_unicode.py --group armenian-georgian-notices` | passage boundaries, question marks, literal script identity and negation |
| `training-unicode-bidi.json` | `verify_unicode.py --group bidi` | isolates, Arabic letters, canonical brackets and overflow |
| `training-unicode-hebrew.json` | `verify_unicode.py --group hebrew` | Hebrew coverage, mirrored glyphs and logical byte spans |
| `training-unicode-arabic.json` | `verify_unicode.py --group arabic` | Extended-C ordinal, transparent marks and duplicate scalars across DER pages |
| `training-unicode-hebrew-arabic-notices.json` | `verify_unicode.py --group hebrew-arabic-notices` | RTL punctuation, negation and cross-script flight codes |
| `training-unicode-syriac.json` | `verify_unicode.py --group syriac` | Supplement ordinal, Dalath Rish and word-final Alaph |
| `training-unicode-syriac-notices.json` | `verify_unicode.py --group syriac-notices` | paragraph boundaries, literal dots and negation |
| `training-unicode-thaana.json` | `verify_unicode.py --group thaana` | block ordinal, vowel and sukun boundaries, display and mixed digit sets |
| `training-unicode-thaana-notices.json` | `verify_unicode.py --group thaana-notices` | literal vowel length, missing sukun and negation |
| `training-unicode-nko.json` | `verify_unicode.py --group nko` | block ordinal, transparent joining, tone display and RTL domain names |
| `training-unicode-nko-notices.json` | `verify_unicode.py --group nko-notices` | punctuation, tone preservation and literal NKo digits |
| `training-unicode-devanagari.json` | `verify_unicode.py --group devanagari` | block ordinal, GB9c, canonical exclusions and nukta ordering |
| `training-unicode-devanagari-notices.json` | `verify_unicode.py --group devanagari-notices` | double danda, literal nukta, virama and digits |
| `training-unicode-bengali.json` | `verify_unicode.py --group bengali` | block ordinal, GB9c, excluded nukta letter and AU composition |
| `training-unicode-bengali-notices.json` | `verify_unicode.py --group bengali-notices` | abbreviation, literal nukta, distinct vowels and digits |
| `training-unicode-gurmukhi.json` | `verify_unicode.py --group gurmukhi` | block ordinal, virama, addak boundary and excluded nukta letter |
| `training-unicode-gurmukhi-notices.json` | `verify_unicode.py --group gurmukhi-notices` | abbreviation, literal nukta, addak and digits |
| `training-unicode-gujarati.json` | `verify_unicode.py --group gujarati` | block ordinal, virama, vowel boundaries and ZHA |
| `training-unicode-gujarati-notices.json` | `verify_unicode.py --group gujarati-notices` | abbreviation, literal nukta, candra O and digits |
| `training-unicode-odia.json` | `verify_unicode.py --group odia` | Oriya block ordinal, virama, nukta exclusion and AI composition |
| `training-unicode-odia-notices.json` | `verify_unicode.py --group odia-notices` | literal fractions, nukta, AU versus O and digit substitutions |
| `training-unicode-tamil.json` | `verify_unicode.py --group tamil` | Tamil block ordinal, pulli, AU and OO composition, spacing marks in training |
| `training-unicode-tamil-notices.json` | `verify_unicode.py --group tamil-notices` | number ten, pulli, O versus OO and digit substitutions |
| `training-unicode-telugu.json` | `verify_unicode.py --group telugu` | Telugu block ordinal, virama, AI composition, fraction digits and training mark selection |
| `training-unicode-telugu-notices.json` | `verify_unicode.py --group telugu-notices` | fraction digits, virama, AI versus E and digit substitutions |
| `training-unicode-kannada.json` | `verify_unicode.py --group kannada` | Kannada block ordinal, virama boundaries, both stages of OO composition and mark sampling |
| `training-unicode-kannada-notices.json` | `verify_unicode.py --group kannada-notices` | virama, OO versus O, EE versus E and digit substitutions |
| `training-unicode-malayalam.json` | `verify_unicode.py --group malayalam` | Malayalam block ordinal, virama, AU composition, fractions and mark sampling |
| `training-unicode-malayalam-notices.json` | `verify_unicode.py --group malayalam-notices` | virama, OO versus O, chillu N, digits and AU |
| `training-unicode-knowledge-epoch.json` | `verify_unicode.py --group knowledge-epoch` | mixed reads, active and stale leases, missing authority, registry drift and proof substitution |
| `training-unicode-sinhala.json` | `verify_unicode.py --group sinhala` | Block IDs, virama, recursive vowels, numerals and held-out marks |
| `training-unicode-sinhala-notices.json` | `verify_unicode.py --group sinhala-notices` | Virama, vowel length and quality, Lith digits and punctuation |
| `training-unicode-query-program.json` | `verify_unicode.py --group query-program` | Mask bytes, Q8 refusal, pressure, dispatch order, sum fusion and native grants |
| `training-unicode-thai.json` | `verify_unicode.py --group thai` | Thai block, currency, digits, mark order and vowel contractions |
| `training-unicode-thai-notices.json` | `verify_unicode.py --group thai-notices` | Thai digits, tone, SARA AM and direction |
| `training-unicode-tibetan.json` | `verify_unicode.py --group tibetan` | Block ID, Common symbols, signed half zero and vowel order |
| `training-unicode-tibetan-notices.json` | `verify_unicode.py --group tibetan-notices` | Native digits, shad boundaries and tsheg separation |
| `training-unicode-hangul-storage.json` | `verify_unicode.py --group hangul-storage` | Global row offsets, table digests and ordered IDs |
| `training-unicode-hangul.json` | `verify_unicode.py --group hangul` | Wrong algorithmic name and missing final consonant |
| `training-unicode-hangul-notices.json` | `verify_unicode.py --group hangul-notices` | Compatibility folding, raw Jamo span loss and ambiguous platforms |
| `training-unicode-query-batch.json` | `verify_unicode.py --group query-batch` | Fractional shares, masks, reranking, epochs, prices and C lane accumulation |
| `training-slm-offline-rag.json` | `verify_unicode.py --group offline-rag` | source byte offsets, proposal support and hidden conflicts |
| `training-slm-reasoning.json` | `verify_unicode.py --group reasoning` | score substitution for the engine |
| `training-slm-prealign.json` | `verify_unicode.py --group prealign` | record labels and ledger parent direction |
| `training-slm-router.json` | `verify_ml_components.py --require-torch` | self-labeled router |
| `training-slm.json` | `training/tools/unicode/verify_unicode.py --group slm-1` | scalar alignment, normalization spans, receipt checks and feature reduction |
| `training-langref.json` | `training/tools/verify_langref.py` | the document drifting from the code, and the code from the document |
| `database-sources.json` | `training/tools/verify_database.py --sources-only` | source identity, expiry, revocation, receipt integrity, admission and the next build |
| `training-database.json` | `training/tools/verify_database.py` | the table, the grammar, the planner, publication, and the thresholds |
| `training-embeddings.json` | `training/tools/verify_embeddings.py` | the stored derived column, and each of its fallbacks |
