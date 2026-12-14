// Stateless chart kernels. Arrays are contiguous and owned by the caller.
#define _POSIX_C_SOURCE 200809L
#include <math.h>
#include <stdint.h>
#include <stddef.h>
#include <time.h>

void heikin_ashi(size_t count, const double *open, const double *high,
                 const double *low, const double *close, double *out) {
    double *h = out + count, *l = h + count, *c = l + count;
    for (size_t i = 0; i < count; ++i) {
        out[i] = i ? (out[i-1] + c[i-1]) / 2 : (open[i] + close[i]) / 2;
        c[i] = (open[i] + high[i] + low[i] + close[i]) / 4;
        // Propagate missing observations like numpy.maximum/minimum, not fmax/fmin.
        if (isnan(out[i]) || isnan(c[i])) {
            h[i] = l[i] = NAN;
        } else {
            double top = out[i] > c[i] ? out[i] : c[i];
            double bottom = out[i] < c[i] ? out[i] : c[i];
            h[i] = high[i] > top ? high[i] : top;
            l[i] = low[i] < bottom ? low[i] : bottom;
        }
    }
}

static void pair(char *p, int n) {
    p[0] = '0' + n / 10;
    p[1] = '0' + n % 10;
}

// The provider supplies the historical UTC offset for each bar, including
// both instances of a repeated hour. Never change process-wide TZ or locale.
int iso_seconds(size_t count, const int64_t *utc, const int64_t *local,
                char *out, size_t width) {
    if (width != 19 && width != 25) return 0;
    for (size_t i = 0; i < count; ++i, out += width) {
        time_t t = local[i];
        struct tm parts;
        if (!gmtime_r(&t, &parts) || parts.tm_year < -1899 || parts.tm_year > 8099) return 0;
        int year = parts.tm_year + 1900;
        pair(out, year / 100); pair(out + 2, year % 100);
        out[4] = '-'; pair(out + 5, parts.tm_mon + 1);
        out[7] = '-'; pair(out + 8, parts.tm_mday);
        out[10] = 'T'; pair(out + 11, parts.tm_hour);
        out[13] = ':'; pair(out + 14, parts.tm_min);
        out[16] = ':'; pair(out + 17, parts.tm_sec);
        if (width == 25) {
            int64_t delta = local[i] - utc[i];
            if (delta <= -86400 || delta >= 86400 || delta % 60) return 0;
            out[19] = delta < 0 ? '-' : '+';
            int minutes = (int)(delta < 0 ? -delta : delta) / 60;
            pair(out + 20, minutes / 60);
            out[22] = ':'; pair(out + 23, minutes % 60);
        }
    }
    return 1;
}
