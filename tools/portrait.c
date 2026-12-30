/* CPU-only ONNX Runtime bridge. All image buffers are packed RGB bytes. */
#include "onnxruntime_c_api.h"
#include <stdio.h>
#include <math.h>

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT
#endif

typedef struct {
    const OrtApi *api;
    OrtEnv *env;
    OrtSession *session;
    OrtMemoryInfo *memory;
} Model;

#define CHECK(call) do { status = api->call; if (status) goto done; } while (0)
static void error(const OrtApi *api, OrtStatus *status, char *message) {
    snprintf(message, 512, "%s", api->GetErrorMessage(status));
    api->ReleaseStatus(status);
}

EXPORT void close_model(Model *m) {
    if (!m) return;
    if (m->session) m->api->ReleaseSession(m->session);
    if (m->memory) m->api->ReleaseMemoryInfo(m->memory);
    if (m->env) m->api->ReleaseEnv(m->env);
    free(m);
}

EXPORT Model *open_model(const OrtApiBase *base, const ORTCHAR_T *path, int threads, char *message) {
    const OrtApi *api = base->GetApi(ORT_API_VERSION);
    if (!api) return NULL;
    Model *m = calloc(1, sizeof(Model));
    if (!m) return NULL;
    m->api = api;
    OrtStatus *status;
    OrtSessionOptions *opts = NULL;
    CHECK(CreateEnv(ORT_LOGGING_LEVEL_ERROR, "Fotogran", &m->env));
    CHECK(DisableTelemetryEvents(m->env));
    CHECK(CreateCpuMemoryInfo(OrtArenaAllocator, OrtMemTypeDefault, &m->memory));
    CHECK(CreateSessionOptions(&opts));
    CHECK(SetIntraOpNumThreads(opts, threads));
    CHECK(AddSessionConfigEntry(opts, "session.intra_op.allow_spinning", "0"));
    CHECK(DisableCpuMemArena(opts));
    CHECK(CreateSession(m->env, path, opts, &m->session));
done:
    if (opts) api->ReleaseSessionOptions(opts);
    if (status) {
        error(api, status, message);
        close_model(m);
        return NULL;
    }
    return m;
}

// 0 = YuNet (BGR), 1 = GFPGAN (RGB -1..1), 2 = Real-ESRGAN (RGB 0..1).
EXPORT int predict(Model *m, int kind, const unsigned char *rgb, int w, int h,
                   void *dst, size_t capacity, char *message) {
    if (w < 1 || h < 1 || w > 640 || h > 640) return 0;
    const OrtApi *api = m->api;
    OrtStatus *status = NULL;
    OrtValue *input = NULL, *outputs[9] = {0};
    const char *names[] = {"cls_8","cls_16","cls_32","obj_8","obj_16","obj_32","kps_8","kps_16","kps_32"};
    const char *in = "input";
    const int count = kind == 0 ? 9 : 1;
    const int64_t shape[] = {1, 3, h, w};
    int n = w*h, ok = 0;
    float *data = malloc(3*n*sizeof(float));
    if (!data) return 0;
    for (int c = 0; c < 3; c++) {
        for (int i = 0; i < n; i++) {
            float x = rgb[3*i + (kind ? c : 2-c)];
            data[c*n+i] = kind == 1 ? x/127.5f-1 : kind == 2 ? x/255.f : x;
        }
    }
    if (kind) names[0] = kind == 1 ? "1288" : "output";
    CHECK(CreateTensorWithDataAsOrtValue(m->memory, data, 3*n*sizeof(float), shape, 4,
                                         ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &input));
    const OrtValue *inputs[] = {input};
    CHECK(Run(m->session, NULL, &in, inputs, 1, names, count, outputs));
    size_t written = 0;
    for (int j = 0; j < count; j++) {
        OrtTensorTypeAndShapeInfo *info = NULL;
        CHECK(GetTensorTypeAndShape(outputs[j], &info));
        size_t length;
        ONNXTensorElementDataType type;
        status = api->GetTensorShapeElementCount(info, &length);
        if (!status) status = api->GetTensorElementType(info, &type);
        api->ReleaseTensorTypeAndShapeInfo(info);
        if (status || type != ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT) goto done;
        float *values = NULL;
        CHECK(GetTensorMutableData(outputs[j], (void **)&values));
        if (!kind) {
            if (length > (capacity-written)/sizeof(float)) goto done;
            memcpy((unsigned char *)dst + written, values, length*sizeof(float));
            written += length*sizeof(float);
        } else {
            if (length != capacity || length % 3) goto done;
            size_t pixels = length/3;
            for (int c = 0; c < 3; c++) {
                for (size_t i = 0; i < pixels; i++) {
                    float x = values[c*pixels+i];
                    if (!isfinite(x)) goto done;
                    x = kind == 1 ? (x+1)*127.5f : x*255.f;
                    ((unsigned char *)dst)[3*i+c] = x < 0 ? 0 : x > 255 ? 255 : (unsigned char)(x+.5f);
                }
            }
            written = length;
        }
    }
    ok = written == capacity;
done:
    for (int i = 0; i < count; i++) if (outputs[i]) api->ReleaseValue(outputs[i]);
    if (input) api->ReleaseValue(input);
    free(data);
    if (status) error(api, status, message);
    return ok;
}
