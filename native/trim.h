#pragma once
#include <vector>
#include "audio.h"

namespace audio {
// Complex transform of a power-of-two size, split into real and imaginary parts.
class Fourier {
    std::vector<float> cosine, sine, tempR, tempI;
public:
    const int size;
    explicit Fourier(int n) : cosine(n/2), sine(n/2), tempR(n), tempI(n), size(n) {
        for (int i=0;i<n/2;++i) {
            double angle = 6.283185307179586*i/n;
            cosine[i] = float(cos(angle));
            sine[i] = float(-sin(angle));
        }
    }
    // Swapping the two parts gives the inverse, without its 1/size.
    void run(float* re, float* im) {
        float *aR=re, *aI=im, *bR=tempR.data(), *bI=tempI.data();
        const int half = size/2;
        for (int run=1, groups=half; groups>=1; run*=2, groups/=2) {
            for (int g=0;g<groups;++g) {
                const float c = cosine[g*run], s = sine[g*run];
                const float *__restrict xR=aR+g*run, *__restrict xI=aI+g*run;
                const float *__restrict yR=xR+half, *__restrict yI=xI+half;
                float *__restrict pR=bR+2*g*run, *__restrict pI=bI+2*g*run;
                float *__restrict qR=pR+run, *__restrict qI=pI+run;
                for (int k=0;k<run;++k) {
                    float dR = xR[k]-yR[k], dI = xI[k]-yI[k];
                    pR[k] = xR[k]+yR[k];
                    pI[k] = xI[k]+yI[k];
                    qR[k] = dR*c-dI*s;
                    qI[k] = dR*s+dI*c;
                }
            }
            std::swap(aR,bR);
            std::swap(aI,bI);
        }
        if (aR != re) {
            std::copy_n(aR,size,re);
            std::copy_n(aI,size,im);
        }
    }
};

// Cuts peaks at the ceiling, but lets the error of the cut only be as strong as the
// music around it can hide (spreading and tonality rules from perceptual coding).
// Only that error is added to the delayed input, so quieter passages pass untouched.
// Below 80 kHz it works at twice the rate, to see the peaks between samples too.
class Trimmer {
    static constexpr int passes = 8;
    static constexpr float roof = Processor::ceiling;
    const int size, hop, up, wide;
    int bands = 0, pos = 0;
    Fourier fourier;
    std::vector<Frame> input, error, fresh, ready;
    std::vector<float> window, frameL, frameR, errorL, errorR, workL, workR, allowed[2];
    std::vector<int> band, count;
    std::vector<double> spread, energy, logs, hidden;

    static int frameSize(int rate) {
        int n = 256;
        while (n < rate*0.03) n *= 2;
        return n;
    }

    void allow(int channel) {
        for (int k=0;k<=size/2;++k) {
            int m = (wide-k)&(wide-1);
            float re = channel ? workR[k]+workR[m] : workL[k]+workL[m];
            float im = channel ? workL[m]-workL[k] : workR[k]-workR[m];
            double power = 0.25*(double(re)*re+double(im)*im)+1e-9;
            energy[k+1] = energy[k]+power;
            logs[k+1] = logs[k]+log(power);
        }
        // A tone hides less than noise does: 16 dB below itself against 6 dB.
        // Bass bands have two or three bins, too few to tell, so look at twelve or more.
        for (int b=0,k=0;b<bands;k+=count[b++]) {
            int from = std::clamp(k+count[b]/2-6,0,k), to = min(size/2+1,max(k+count[b],from+12));
            double flat = exp((logs[to]-logs[from])/(to-from))/((energy[to]-energy[from])/(to-from));
            double tonal = std::clamp(1-1.6*flat,0.0,1.0);
            hidden[b] = (energy[k+count[b]]-energy[k])*pow(10.0,-0.6-tonal);
        }
        for (int b=0,k=0;b<bands;++b) {
            double total = 0;
            for (int j=0;j<bands;++j) total += spread[b*bands+j]*hidden[j];
            for (int i=0;i<count[b];++i) allowed[channel][k++] = float(up*up*total/count[b]);
        }
    }

    void limitSpectrum() {
        for (int k=0;k<=size/2;++k) {
            int m = (wide-k)&(wide-1);
            // Both channels share one transform: left is the even part, right the odd.
            float lR = 0.5f*(workL[k]+workL[m]), lI = 0.5f*(workR[k]-workR[m]);
            float rR = 0.5f*(workL[k]-workL[m]), rI = 0.5f*(workR[k]+workR[m]);
            float gl = min(1.f,sqrtf(allowed[0][k]/(lR*lR+lI*lI+1e-12f)));
            float gr = min(1.f,sqrtf(allowed[1][k]/(rR*rR+rI*rI+1e-12f)));
            lR *= gl; lI *= gl; rR *= gr; rI *= gr;
            workL[k] = lR+rR; workR[k] = lI+rI;
            workL[m] = lR-rR; workR[m] = rI-lI;
        }
        dropImages();
    }

    // Nothing above the original bandwidth when working at twice the rate.
    void dropImages() {
        if (up == 1) return;
        std::fill(workL.begin()+size/2,workL.end()-size/2+1,0.f);
        std::fill(workR.begin()+size/2,workR.end()-size/2+1,0.f);
    }

    void cut() {
        std::fill(workL.begin(),workL.end(),0.f);
        std::fill(workR.begin(),workR.end(),0.f);
        for (int i=0;i<size;++i) {
            workL[i*up] = input[i].l*window[i*up];
            workR[i*up] = input[i].r*window[i*up];
        }
        fourier.run(workL.data(),workR.data());
        allow(0);
        allow(1);
        dropImages();
        fourier.run(workR.data(),workL.data());
        for (int i=0;i<wide;++i) {
            frameL[i] = workL[i]/size;
            frameR[i] = workR[i]/size;
        }
        std::fill(errorL.begin(),errorL.end(),0.f);
        std::fill(errorR.begin(),errorR.end(),0.f);
        const float scale = 1.f/wide;
        for (int pass=0;pass<passes;++pass) {
            auto step = [this](const float* __restrict x, float* __restrict e, float* __restrict out) {
                for (int i=0;i<wide;++i) {
                    float top = roof*window[i], y = x[i]+e[i];
                    out[i] = e[i]-1.6f*(y-max(-top,min(top,y)));
                }
            };
            step(frameL.data(),errorL.data(),workL.data());
            step(frameR.data(),errorR.data(),workR.data());
            fourier.run(workL.data(),workR.data());
            limitSpectrum();
            fourier.run(workR.data(),workL.data());
            for (int i=0;i<wide;++i) {
                errorL[i] = workL[i]*scale;
                errorR[i] = workR[i]*scale;
            }
        }
        // Windows a quarter apart add up to two.
        for (int i=0;i<size;++i) {
            error[i].l += 0.5f*errorL[i*up];
            error[i].r += 0.5f*errorR[i*up];
        }
    }

    void advance() {
        std::copy(input.begin()+hop,input.end(),input.begin());
        std::copy(fresh.begin(),fresh.end(),input.end()-hop);
        std::copy(error.begin()+hop,error.end(),error.begin());
        std::fill(error.end()-hop,error.end(),Frame{});
        float peak = 0;
        for (auto& x : input) peak = max(peak,max(std::abs(x.l),std::abs(x.r)));
        // Peaks between samples can pass the ceiling when the samples do not.
        if (enabled && peak > roof*0.7f) cut();
        for (int i=0;i<hop;++i) ready[i] = {input[i].l+error[i].l,input[i].r+error[i].r};
        pos = 0;
    }

public:
    bool enabled = false;
    explicit Trimmer(int rate) : size(frameSize(rate)), hop(size/4), up(rate<80000 ? 2 : 1), wide(size*up),
        fourier(wide), input(size), error(size), fresh(hop), ready(hop), window(wide), frameL(wide), frameR(wide),
        errorL(wide), errorR(wide), workL(wide), workR(wide), band(size/2+1) {
        for (auto& a : allowed) a.resize(size/2+1);
        for (int i=0;i<wide;++i) window[i] = float(0.5-0.5*cos(6.283185307179586*i/wide));
        std::vector<double> centre;
        double start = 0;
        for (int k=0;k<=size/2;++k) {
            double hz = double(k)*rate/size;
            double bark = 13*atan(0.00076*hz)+3.5*atan(hz/7500*(hz/7500));
            if (k==0 || bark-start >= 0.5) {
                start = bark;
                count.push_back(0);
                centre.push_back(0);
            }
            band[k] = int(count.size())-1;
            ++count.back();
            centre.back() += bark;
        }
        bands = int(count.size());
        energy.resize(size/2+2); logs.resize(size/2+2); hidden.resize(bands); spread.resize(bands*bands);
        for (int b=0;b<bands;++b) {
            double sum = 0;
            for (int j=0;j<bands;++j) {
                double d = centre[b]/count[b]-centre[j]/count[j]+0.474;
                sum += spread[b*bands+j] = pow(10.0,1.581+0.75*d-1.75*sqrt(1+d*d));
            }
            for (int j=0;j<bands;++j) spread[b*bands+j] /= sum;
        }
    }
    int latency() const { return size; }
    void process(Frame* data, int n) {
        for (int i=0;i<n;++i) {
            Frame out = ready[pos];
            fresh[pos] = data[i];
            data[i] = out;
            if (++pos == hop) advance();
        }
    }
};

enum Mode { Clean, Dense, Max };

// Max lets peaks through the first limiter, trims them, and a second limiter
// catches what could not be hidden. That path is about 50 ms late, so Clean and
// Dense play straight from the first limiter and a short fade joins the two.
class Chain {
    static constexpr int grid = 64;
    Processor first, last;
    Trimmer trimmer;
    const float fadeStep;
    float mix = 0;
    int phase = 0;
public:
    Chain(int rate, double fade) : first(rate,fade), last(rate,0), trimmer(rate), fadeStep(50.f/rate) {}
    int latency() const { return first.latency(); }
    Stats process(const Frame* src, Frame* dst, int n, double db, Mode mode, bool mute) {
        Stats total;
        const bool maximum = mode==Max;
        for (int done=0;done<n;) {
            // Peaks may pass the ceiling only while the late path plays alone.
            const bool pushing = maximum && mix==1;
            if (phase == 0) {
                first.raise(pushing ? float(pow(10.0,std::clamp(3.5+db/4,0.0,5.5)/20)) : 1.f);
                first.gentle = last.gentle = pushing;
            }
            const int count = min(n-done,grid-phase);
            phase = (phase+count)%grid;
            Frame late[grid];
            Frame* out = dst+done;
            Stats now = first.process(src+done,out,count,db,mode!=Clean,mute);
            std::copy_n(out,count,late);
            trimmer.enabled = last.enabled = mix>0;
            trimmer.process(late,count);
            Stats after = last.process(late,late,count,0,false,mute);
            const bool toLate = maximum || first.raised();
            if (mix>0 || toLate) {
                now.squares = 0;
                now.output = 0;
                for (int i=0;i<count;++i) {
                    mix = std::clamp(mix+(toLate ? fadeStep : -fadeStep),0.f,1.f);
                    out[i].l += mix*(late[i].l-out[i].l);
                    out[i].r += mix*(late[i].r-out[i].r);
                    if (mix == 1) out[i] = late[i];
                    now.output = max(now.output,max(std::abs(out[i].l),std::abs(out[i].r)));
                    now.squares += double(out[i].l)*out[i].l+double(out[i].r)*out[i].r;
                }
                now.lowest *= after.lowest;
            }
            total.input = max(total.input,now.input);
            total.output = max(total.output,now.output);
            total.lowest = min(total.lowest,now.lowest);
            total.squares += now.squares;
            done += count;
        }
        return total;
    }
};
}
