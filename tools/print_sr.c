/* Single-channel subpixel CNN. Row-major weights from tools/train_print.py. */
#include <stddef.h>

typedef struct {
    float w1[25][32], b1[32];
    float w2[32][16], b2[16];
    float w3[16][4], b3[4];
} Model;

static inline float relu(float x) { return x > 0 ? x : 0; }

static inline size_t edge(size_t pos, size_t length) {
    return pos < 2 ? 0 : (pos - 2 < length ? pos - 2 : length - 1);
}

#ifdef _WIN32
__declspec(dllexport)
#endif
void predict(const Model *m, const unsigned char *src, size_t width, size_t height,
             size_t top, size_t bottom, unsigned char *dst) {
    /* Workers read the same input but write disjoint rows of the 2x detail map. */
    for (size_t y = top; y < bottom; ++y) {
        const unsigned char *line[5];
        for (int i = 0; i < 5; ++i) line[i] = src + edge(y + i, height) * width;
        for (size_t x = 0; x < width; ++x) {
            float a[32], b[16], out[4];
            for (int j = 0; j < 32; ++j) a[j] = m->b1[j];
            const int center = line[2][x];
            for (int i = 0; i < 25; ++i) {
                int sample = line[i / 5][edge(x + i % 5, width)];
                float input = (sample - center) * (1.f / 48);
                for (int j = 0; j < 32; ++j) a[j] += input * m->w1[i][j];
            }
            for (int j = 0; j < 16; ++j) b[j] = m->b2[j];
            for (int i = 0; i < 32; ++i) {
                float value = relu(a[i]);
                for (int j = 0; j < 16; ++j) b[j] += value * m->w2[i][j];
            }
            for (int j = 0; j < 4; ++j) out[j] = m->b3[j];
            for (int i = 0; i < 16; ++i) {
                float value = relu(b[i]);
                for (int j = 0; j < 4; ++j) out[j] += value * m->w3[i][j];
            }
            /* Four samples per brightness level, midpoint 128. Pixel shuffle. */
            for (int j = 0; j < 4; ++j) {
                float v = 128.5f + 48.f * out[j];
                dst[(2*y + j/2) * (2*width) + 2*x + j%2] =
                    v > 0 ? (v < 255 ? (unsigned char)v : 255) : 0;
            }
        }
    }
}
