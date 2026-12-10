#include <string.h>

/* 上游使用了未随 bitvector.h 发布的宏；大小遵循同文件的 BVSIZE。 */
#define bit_zero(vector, bits) memset((vector), 0, (bits) / 8 + 1)
#define bit_setall(vector, bits) memset((vector), 255, (bits) / 8 + 1)
