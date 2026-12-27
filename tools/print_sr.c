/* Single-channel residual CNN. Row-major weights from tools/train_print.py. */
#include <stddef.h>

static inline float relu(float x) { return x > 0 ? x : 0; }

static inline float clamp(float x, float limit) {
    return x < -limit ? -limit : (x > limit ? limit : x);
}

static inline size_t edge(size_t pos, size_t length, int radius) {
    if (pos < (size_t)radius) return 0;
    pos -= radius;
    return pos < length ? pos : length - 1;
}

/* Specialize the fixed layer widths so Clang can vectorize the inner loops. */
static inline __attribute__((always_inline)) void forward(const float *w1, const unsigned char *src, size_t width,
                           size_t height, size_t top, size_t bottom, unsigned char *dst,
                           int side, int first, int second, int factor, int sharpen) {
    const int outputs = factor*factor;
    const int radius = side / 2;
    const float *b1 = w1 + side*side*first, *w2 = b1 + first;
    const float *b2 = w2 + first*second, *w3 = b2 + second;
    const float *b3 = w3 + second*outputs;

    /* Workers read the same input but write disjoint rows of the detail map. */
    for (size_t y = top; y < bottom; ++y) {
        const unsigned char *line[9];
        for (int i = 0; i < side; ++i) line[i] = src + edge(y + i, height, radius) * width;
        for (size_t x = 0; x < width; ++x) {
            float a[64], b[32], out[4];
            for (int j = 0; j < first; ++j) a[j] = b1[j];
            const int center = line[radius][x];
            int low = center, high = center, sum = 0;
            for (int row = 0; row < side; ++row) {
                for (int col = 0; col < side; ++col) {
                    int i = row*side + col;
                    int sample = line[row][edge(x + col, width, radius)];
                    if (sample < low) low = sample;
                    if (sample > high) high = sample;
                    sum += sample;
                    if (center == sample) continue;
                    float input = (sample - center) * (1.f / 48);
                    for (int j = 0; j < first; ++j) a[j] += input * w1[i*first+j];
                }
            }
            for (int j = 0; j < second; ++j) b[j] = b2[j];
            for (int i = 0; i < first; ++i) {
                float value = relu(a[i]);
                for (int j = 0; j < second; ++j) b[j] += value * w2[i*second+j];
            }
            for (int j = 0; j < outputs; ++j) out[j] = b3[j];
            for (int i = 0; i < second; ++i) {
                float value = relu(b[i]);
                for (int j = 0; j < outputs; ++j) out[j] += value * w3[i*outputs+j];
            }
            /* Keep local extrema from acquiring a second, brighter outline. */
            int margin = high - center < center - low ? high - center : center - low;
            float limit = (factor == 1 ? 20 : 10) + 3*margin;
            for (int j = 0; j < outputs; ++j) {
                float delta = 48.f * out[j];
                if (sharpen) {
                    delta += clamp(center - sum / 25.f, 20.f);
                    /* Avoid emphasizing JPEG blocks on nearly flat surfaces. */
                    if (high - low < 32) delta *= (high - low) / 32.f;
                }
                float v = 128.5f + clamp(delta, limit);
                dst[(factor*y + j/factor) * (factor*width) + factor*x + j%factor] =
                    v > 0 ? (v < 255 ? (unsigned char)v : 255) : 0;
            }
        }
    }
}

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT
#endif

EXPORT void refine(const float *weights, const unsigned char *src, size_t width,
                    size_t height, size_t top, size_t bottom, unsigned char *dst) {
    forward(weights, src, width, height, top, bottom, dst, 5, 32, 16, 1, 1);
}

EXPORT void restore(const float *weights, const unsigned char *src, size_t width,
                    size_t height, size_t top, size_t bottom, unsigned char *dst) {
    forward(weights, src, width, height, top, bottom, dst, 9, 64, 32, 2, 0);
}

EXPORT void deblock(const float *weights, const unsigned char *src, size_t width,
                    size_t height, size_t top, size_t bottom, unsigned char *dst) {
    forward(weights, src, width, height, top, bottom, dst, 5, 32, 16, 1, 0);
}
