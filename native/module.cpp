#define PY_SSIZE_T_CLEAN
#define NOMINMAX
#include <Python.h>
#include <new>
#include "trim.h"

using namespace audio;

static PyObject* invalid(const char* reason) {
    PyErr_SetString(PyExc_ValueError,reason);
    return nullptr;
}

static constexpr char name[] = "loudcore.Chain";
static void destroy(PyObject* obj) {
    delete static_cast<Chain*>(PyCapsule_GetPointer(obj,name));
}

static PyObject* create(PyObject*, PyObject* args) {
    int rate;
    double fade = 1.5;
    if (!PyArg_ParseTuple(args,"i|d",&rate,&fade)) return nullptr;
    if (rate<8000 || rate>384000 || !(fade>=0 && fade<=10)) return invalid("bad rate or fade");
    Chain* p;
    try { p = new Chain(rate,fade); }
    catch (const std::bad_alloc&) { return PyErr_NoMemory(); }
    PyObject* state = PyCapsule_New(p,name,destroy);
    if (!state) { delete p; return nullptr; }
    return Py_BuildValue("Ni",state,p->latency());
}

struct View {
    Py_buffer buf{};
    ~View() { if (buf.obj) PyBuffer_Release(&buf); }
    bool open(PyObject* obj) { return PyObject_GetBuffer(obj,&buf,PyBUF_SIMPLE)==0; }
    bool stereo() const { return buf.len%8==0 && buf.len<=8*384000; }
};

static PyObject* process(PyObject*, PyObject* args) {
    PyObject *state,*source;
    double db;
    int mode,mute=0;
    if (!PyArg_ParseTuple(args,"OOdi|p",&state,&source,&db,&mode,&mute)) return nullptr;
    auto* p = static_cast<Chain*>(PyCapsule_GetPointer(state,name));
    if (!p) return nullptr;
    View in;
    if (!in.open(source)) return nullptr;
    if (!in.stereo() || !std::isfinite(db)) return invalid("invalid stereo block or gain");
    if (mode<Clean || mode>Max) return invalid("invalid mode");
    PyObject* out = PyBytes_FromStringAndSize(nullptr,in.buf.len);
    if (!out) return nullptr;
    auto stats = p->process(static_cast<const Frame*>(in.buf.buf),
        reinterpret_cast<Frame*>(PyBytes_AS_STRING(out)),int(in.buf.len/8),db,Mode(mode),mute);
    return Py_BuildValue("Nfffd",out,stats.input,stats.output,stats.lowest,stats.squares);
}

// Windows PCM is little-endian. Capture may include more than two channels.
static float unpack(const unsigned char* b, int bits) {
    if (bits==16) { int16_t v; memcpy(&v,b,2); return v/32768.f; }
    if (bits==24) return (b[0]+256*b[1]+65536*int(int8_t(b[2])))/8388608.f;
    if (bits==32) { int32_t v; memcpy(&v,b,4); return v/2147483648.f; }
    float v; memcpy(&v,b,4); return v;
}

static PyObject* decode(PyObject*, PyObject* args) {
    PyObject* source;
    int channels,bits,stride;
    if (!PyArg_ParseTuple(args,"Oiii",&source,&channels,&bits,&stride)) return nullptr;
    View in;
    if (!in.open(source)) return nullptr;
    int size = bits==0 ? 4 : bits/8;
    if ((bits!=0 && bits!=16 && bits!=24 && bits!=32) || channels<1 || channels>256 ||
        stride<channels*size || in.buf.len%stride || in.buf.len/stride>384000)
        return invalid("unsupported capture format");
    auto frames = in.buf.len/stride;
    auto* src = static_cast<const unsigned char*>(in.buf.buf);
    PyObject* out = PyBytes_FromStringAndSize(nullptr,frames*8);
    if (!out) return nullptr;
    auto* dst = reinterpret_cast<Frame*>(PyBytes_AS_STRING(out));
    for (Py_ssize_t i=0;i<frames;++i,src+=stride)
        dst[i] = {unpack(src,bits),unpack(src+(channels==1 ? 0 : size),bits)};
    return out;
}

static PyObject* encode(PyObject*, PyObject* args) {
    PyObject* source;
    int bits;
    if (!PyArg_ParseTuple(args,"Oi",&source,&bits)) return nullptr;
    View in;
    if (!in.open(source)) return nullptr;
    if (!in.stereo() || (bits!=16 && bits!=24 && bits!=32)) return invalid("bad PCM format");
    auto* src = static_cast<const float*>(in.buf.buf);
    auto n = in.buf.len/4;
    PyObject* out = PyBytes_FromStringAndSize(nullptr,n*(bits==16 ? 2 : 4));
    if (!out) return nullptr;
    char* dst = PyBytes_AS_STRING(out);
    for (Py_ssize_t i=0;i<n;++i) {
        double x = std::isfinite(src[i]) ? std::clamp(src[i],-1.f,1.f) : 0;
        if (bits==16) reinterpret_cast<int16_t*>(dst)[i] = int16_t(std::nearbyint(x*32767));
        else reinterpret_cast<int32_t*>(dst)[i] = bits==24 ?
            int32_t(std::nearbyint(x*8388607))*256 : int32_t(std::nearbyint(x*2147483647));
    }
    return out;
}

static PyMethodDef methods[] = {
    {"create",create,METH_VARARGS,nullptr}, {"process",process,METH_VARARGS,nullptr},
    {"decode",decode,METH_VARARGS,nullptr}, {"encode",encode,METH_VARARGS,nullptr},
    {nullptr,nullptr,0,nullptr}
};
#ifdef __AVX2__
static PyModuleDef module = {PyModuleDef_HEAD_INIT,"loudfast",nullptr,-1,methods};
PyMODINIT_FUNC PyInit_loudfast() { return PyModule_Create(&module); }
#else
static PyModuleDef module = {PyModuleDef_HEAD_INIT,"loudcore",nullptr,-1,methods};
PyMODINIT_FUNC PyInit_loudcore() { return PyModule_Create(&module); }
#endif
