/* bcir_jer.c calls bcir_crc32, which BCIR defines in bcir_runtime.c; this is the same one-line body
 * so the encoder links without the whole runtime. */
#include <stddef.h>
#include <stdint.h>
#include "bcir_crc32.h"
uint32_t bcir_crc32(const uint8_t *data, size_t len);
uint32_t bcir_crc32(const uint8_t *data, size_t len) {
  if (!data && len) return 0;
  return bcir_crc32_step(0xFFFFFFFFu, data, len) ^ 0xFFFFFFFFu;
}
