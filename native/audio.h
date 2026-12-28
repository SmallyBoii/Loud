#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <emmintrin.h>

namespace audio {
using std::min;
using std::max;
using Pair = __m128d;
struct Frame { float l, r; };
inline Pair add(Pair a, Pair b) { return _mm_add_pd(a,b); }
inline Pair sub(Pair a, Pair b) { return _mm_sub_pd(a,b); }
inline Pair scale(Pair a, double v) { return _mm_mul_pd(a,_mm_set1_pd(v)); }
// Two moving averages give a triangular FIR. Its second difference has just
// three taps. All filters use the same history and share a centre sample.
struct Triangle {
    int width;
    double norm;
    Pair slope{}, sum{};
    Triangle(int rate, int hz) : width(max(1, int(0.443 * rate / hz + 0.5))),
        norm(1.0 / (width * width)) {}
    // Reconstruct the two sums once when returning from Clean.
    void prime(const Pair* x, int center) {
        slope = sum = _mm_setzero_pd();
        for (int j=0;j<width;++j) {
            Pair a = x[(center+width-1-j)&4095], b = x[(center-1-j)&4095];
            slope = add(slope,sub(a,b));
            sum = add(sum,add(scale(a,j+1),scale(b,width-1-j)));
        }
    }
    Pair update(const Pair* x, int center, Pair twice) {
        Pair sides = add(x[(center-width)&4095], x[(center+width)&4095]);
        slope = add(slope, sub(sides, twice));
        sum = add(sum, slope);
        return scale(sum, norm);
    }
};

struct Band {
    double threshold, up, down, env = -90, meanSquare = 0;
    Pair power{};
    double gain = 1, step = 0;
    Band(double ms, double knee, double attack, double release)
      : threshold(knee), up(exp(-ms/attack)), down(exp(-ms/release)) {}
    void tick(int n) {
        meanSquare += 0.065*((power.m128d_f64[0]+power.m128d_f64[1])/(2*n)-meanSquare);
        if (meanSquare<1e-24) meanSquare = 0;
        double level = 10*log10(meanSquare + 1e-12);
        power = _mm_setzero_pd();
        env = level + (level > env ? up : down)*(env-level);
        double d = env-threshold;
        double over = d < -3 ? 0 : d > 3 ? d : (d+3)*(d+3)/12;
        constexpr double dbToLog = 0.11512925464970229;
        double target = over == 0 ? 3.758374042884441 : exp((11.5 - 0.75*over)*dbToLog);
        step = (target-gain)/n;
    }
    Pair apply(Pair signal) {
        power = add(power,_mm_mul_pd(signal,signal));
        gain += step;
        return scale(signal, gain);
    }
};

struct Stats {
    float input = 0, output = 0, lowest = 1;
    double squares = 0;
};

// One instance per capture thread. No allocation, locks or system calls while streaming.
struct Processor {
    static constexpr float ceiling = 0.966050879f;
    const int rate, hop, fade;
    const double ms;
    Triangle low, mid, presence;
    Band bass, voice, treble;
    Pair history[4096]{};
    int cursor = 0, played = 0, pos = 0;
    double mix = 0, volume = 0, target = 0, increment = 0;
    int ramp = 0;
    // Prefix each hop with the end of the preceding, still unscaled hop.
    Frame buffers[2][512 + 8]{};
    Frame *previous = buffers[0]+8, *current = buffers[1]+8;
    float previousPeak = 0, limit = 1, applied = 1;
    double trend = 0, windowPower = 0, lastWindow = 0, change = 1, crests = 0, crestRatio = 10;
    int windowHops = 0;
    int hold = 0, sustain = 0;
    float roof = ceiling, roofTarget = ceiling;
    // Off: only a delay. Gentle: recover slowly, because a later stage takes the short peaks.
    bool enabled = true, gentle = false;

    explicit Processor(int hz, double fadeSeconds)
      : rate(hz), hop(2*((hz+750)/1500)), fade(max(1,int(rate*fadeSeconds))),
        ms(1000.0*hop/rate), low(rate,200), mid(rate,2300), presence(rate,5000),
        bass(ms,-10,20,200), voice(ms,-10,8,150), treble(ms,-12,3,100) {}
    int latency() const { return low.width - 1 + 2*hop; }
    // Let peaks pass the ceiling by this factor, for a later stage to trim.
    void raise(float factor) { roofTarget = ceiling*factor; }
    bool raised() const { return roof > ceiling; }

    static Pair load(const Frame& x) {
        return _mm_cvtps_pd(_mm_loadl_pi(_mm_setzero_ps(),reinterpret_cast<const __m64*>(&x)));
    }
    static void store(Frame& x, Pair value) {
        _mm_storel_pi(reinterpret_cast<__m64*>(&x),_mm_cvtpd_ps(value));
    }

    template<bool steady>
    __forceinline void filter(bool dense) {
        int start = cursor-low.width;
        if (!steady && !dense && !mix) {
            // Preserve the float samples exactly while Clean is at unity.
            for (int i=0;i<hop;++i) {
                history[(cursor+i)&4095] = load(current[i]);
                store(current[i],history[(start+i+1)&4095]);
            }
            cursor = (cursor+hop)&4095;
            return;
        }
        // Only Dense needs fixed-point precision for drift-free running sums.
        Pair bias = _mm_set1_pd(201326592.0);
        if (!steady && dense && !mix) {
            for (int j=1;j<=2*low.width;++j) {
                auto& sample = history[(cursor-j)&4095];
                sample = sub(add(sample,bias),bias);
            }
            low.prime(history,start);
            mid.prime(history,start);
            presence.prime(history,start);
        }
        for (int i=0;i<hop;++i)
            history[(cursor+i)&4095] = sub(add(load(current[i]),bias),bias);
        cursor = (cursor+hop)&4095;
        double step = (dense ? 1 : -1)/(0.15*rate);
        // Local filter state lets the compiler keep accumulators in registers.
        auto l = low, m = mid, h = presence;
        auto b = bass, v = voice, t = treble;
        for (int i=0;i<hop;++i) {
            int c = start+i;
            Pair dry = history[(c+1)&4095];
            Pair twice = scale(history[c&4095],2);
            Pair lo = l.update(history,c,twice);
            Pair lm = m.update(history,c,twice);
            Pair top = h.update(history,c,twice);
            Pair bright = add(sub(dry,lm),scale(sub(top,lm),0.61));
            Pair wet = add(add(b.apply(lo),v.apply(sub(lm,lo))),t.apply(bright));
            if (!steady) {
                mix = std::clamp(mix + step,0.0,1.0);
                wet = add(dry,scale(sub(wet,dry),mix));
            }
            store(current[i],wet);
        }
        low=l; mid=m; presence=h; bass=b; voice=v; treble=t;
        bass.tick(hop); voice.tick(hop); treble.tick(hop);
    }

    __declspec(noinline) void advance(bool dense) {
        if (dense && mix == 1) filter<true>(dense);
        else filter<false>(dense);
        std::copy_n(previous + hop - 8, 8, current - 8);
        __m128 diff{}, power{}, highest{};
        auto prior = _mm_loadu_ps(reinterpret_cast<const float*>(current-2));
        for (int i=0;i<hop;i+=2) {
            auto at = [this,i](int offset) {
                return _mm_loadu_ps(reinterpret_cast<const float*>(current+i+offset));
            };
            // Estimate peaks halfway between samples with an 8-tap sinc
            // (Kaiser beta 2.5, unity DC). Audio stays at its original rate.
            auto sum = _mm_mul_ps(_mm_add_ps(at(-4),at(-3)),_mm_set1_ps(0.6317550735f));
            sum = _mm_add_ps(sum,_mm_mul_ps(_mm_add_ps(at(-5),at(-2)),_mm_set1_ps(-0.1791656751f)));
            sum = _mm_add_ps(sum,_mm_mul_ps(_mm_add_ps(at(-6),at(-1)),_mm_set1_ps(0.0753862034f)));
            sum = _mm_add_ps(sum,_mm_mul_ps(_mm_add_ps(at(-7),at(0)),_mm_set1_ps(-0.0279756018f)));
            highest = _mm_max_ps(highest,_mm_andnot_ps(_mm_set1_ps(-0.0f),sum));
            auto y = at(0);
            auto d = _mm_sub_ps(y,_mm_shuffle_ps(prior,y,_MM_SHUFFLE(1,0,3,2)));
            prior = y;
            diff = _mm_add_ps(diff,_mm_mul_ps(d,d));
            power = _mm_add_ps(power,_mm_mul_ps(y,y));
            highest = _mm_max_ps(highest,_mm_andnot_ps(_mm_set1_ps(-0.0f),y));
        }
        highest = _mm_max_ps(highest,_mm_movehl_ps(highest,highest));
        float nextPeak = max(highest.m128_f32[0],highest.m128_f32[1]);
        auto sum4 = [](__m128 v) {
            v = _mm_add_ps(v,_mm_movehl_ps(v,v));
            return v.m128_f32[0]+v.m128_f32[1];
        };
        double rough = sum4(diff);
        double total = sum4(power);
        auto channels = _mm_add_ps(power, _mm_movehl_ps(power,power));
        double dominant = max(channels.m128_f32[0],channels.m128_f32[1]);

        // Both endpoints of the ramp are constrained by the peak of the
        // entire hop being played. Look one hop ahead to land the attack.
        float top = max(previousPeak,nextPeak);
        // Four dB in about a tenth of a second.
        float slew = float(0.006*ms);
        roof += std::clamp(roofTarget-roof,-slew,slew);
        float cap = enabled && top > roof ? roof/top : 1;
        trend = 0.9*trend + rough*(rate/48000.0)*(rate/48000.0) - 0.003*total;
        if (std::abs(trend)<1e-24) trend=0;
        // Releasing into every cycle of a sustained chord creates sidebands.
        // Compare energy over ~32 ms intervals, independently of absolute volume.
        windowPower += dominant;
        crests += hop*nextPeak*nextPeak;
        if (++windowHops == 24) {
            double diffRatio = std::abs(windowPower-lastWindow)/(windowPower+lastWindow+1e-12);
            change += 0.25*(diffRatio-change);
            crestRatio += 0.3*(crests/(windowPower+1e-12)-crestRatio);
            crests = 0;
            lastWindow = windowPower;
            windowPower = 0;
            windowHops = 0;
        }
        bool steady = change < (crestRatio < 3.8 ? 0.105 : 0.056) && dominant*24 > lastWindow*0.02;
        bool smooth = trend < 0 || steady;
        float goal = limit;
        // A sustained, complex chord can have infrequent high peaks. Hold
        // through beats, but release as soon as the energy stops being steady.
        if (!steady || crestRatio < 3.8) sustain = 0;
        else if (cap < 1 && cap <= limit*1.03f) sustain = int(800/ms);
        else if (sustain) --sustain;
        // Sustain low-frequency peaks across cycles instead of following the waveform.
        if (cap <= limit || (smooth && cap<1 && cap < limit*1.005f)) {
            goal = min(cap,limit);
            hold = smooth ? int(32/ms) : 0;
        } else if (hold > 0 || sustain) {
            if (hold) --hold;
        } else {
            const bool quick = dense && !smooth && !gentle;
            double recovery = quick ? 0.19 : gentle ? 0.02 : 0.007;
            double rise = recovery*(1-limit);
            if (steady && trend >= 0 && cap < 1) rise = min(rise, 0.0015*limit);
            if (quick) rise = min(rise, 0.26*limit);
            goal = min(cap, float(limit + rise));
        }
        float delta = (goal-limit)/hop;
        auto gain = _mm_set_ps(limit+2*delta,limit+2*delta,limit+delta,limit+delta);
        for (int i=0;i<hop;i+=2) {
            auto* slot = reinterpret_cast<float*>(previous+i);
            auto out = _mm_mul_ps(_mm_loadu_ps(slot),gain);
            gain = _mm_add_ps(gain,_mm_set1_ps(2*delta));
            _mm_storeu_ps(slot,_mm_max_ps(_mm_set1_ps(-roof),_mm_min_ps(_mm_set1_ps(roof),out)));
        }
        applied = min(limit,goal);
        limit = goal;
        previousPeak = nextPeak;
        std::swap(previous,current);
        pos = 0;
    }

    Stats process(const Frame* src, Frame* dst, int n, double db, bool dense, bool mute) {
        Stats stats;
        // A 5 ms ramp has the same slope for every packet size.
        double requested = mute ? 0 : pow(10.0,std::clamp(db,-24.0,24.0)/20);
        if (n && requested != target) {
            target = requested;
            ramp = rate/200;
            increment = (target-volume)/ramp;
        }
        Pair inPeak{}, outPeak{}, squares{};
        for (int i=0; i<n;) {
            int count = min(n-i,hop-pos);
            stats.lowest = min(stats.lowest,applied);
            int j = 0;
            if (played>=fade && ramp==0) {
                const auto mult = _mm_set1_ps(float(target));
                const auto sign = _mm_set1_ps(-0.0f);
                __m128 ip{}, op{}, power{};
                for (;j+1<count;j+=2) {
                    auto* slot = reinterpret_cast<float*>(current+pos+j);
                    auto x = _mm_loadu_ps(reinterpret_cast<const float*>(src+i+j));
                    auto y = _mm_loadu_ps(slot);
                    auto mag = _mm_andnot_ps(sign,x);
                    auto valid = _mm_cmple_ps(mag,_mm_set1_ps(16));
                    ip = _mm_max_ps(ip,_mm_and_ps(mag,valid));
                    op = _mm_max_ps(op,_mm_andnot_ps(sign,y));
                    power = _mm_add_ps(power,_mm_mul_ps(y,y));
                    _mm_storeu_ps(slot,_mm_mul_ps(mult,_mm_and_ps(x,valid)));
                    _mm_storeu_ps(reinterpret_cast<float*>(dst+i+j),y);
                }
                inPeak = _mm_max_pd(inPeak,_mm_cvtps_pd(_mm_max_ps(ip,_mm_movehl_ps(ip,ip))));
                outPeak = _mm_max_pd(outPeak,_mm_cvtps_pd(_mm_max_ps(op,_mm_movehl_ps(op,op))));
                squares = add(squares,_mm_cvtps_pd(_mm_add_ps(power,_mm_movehl_ps(power,power))));
            }
            for (;j<count;++j) {
                Pair x = load(src[i+j]);
                Pair magnitude = _mm_andnot_pd(_mm_set1_pd(-0.0),x);
                Pair valid = _mm_cmple_pd(magnitude,_mm_set1_pd(16));
                x = _mm_and_pd(x,valid);
                magnitude = _mm_and_pd(magnitude,valid);
                inPeak = _mm_max_pd(inPeak,magnitude);
                if (ramp) volume = --ramp ? volume+increment : target;
                double v = float(volume);
                if (played<fade) { double t = double(played++)/fade; v *= t*t; }
                Frame& slot = current[pos+j];
                Pair y = load(slot);
                dst[i+j] = slot;
                store(slot,scale(x,v));
                outPeak = _mm_max_pd(outPeak,_mm_andnot_pd(_mm_set1_pd(-0.0),y));
                squares = add(squares,_mm_mul_pd(y,y));
            }
            pos += count;
            i += count;
            if (pos == hop) advance(dense);
        }
        stats.squares = squares.m128d_f64[0]+squares.m128d_f64[1];
        stats.input = float(max(inPeak.m128d_f64[0],inPeak.m128d_f64[1]));
        stats.output = float(max(outPeak.m128d_f64[0],outPeak.m128d_f64[1]));
        return stats;
    }
};
}
