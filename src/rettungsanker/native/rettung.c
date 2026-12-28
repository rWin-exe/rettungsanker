/*
 * rettung.c – Rechenkern von Rettungsanker.
 *
 * Reine Speicherfunktionen: kein Dateizugriff, kein globaler Zustand (threadsicher).
 * Alle Eingaben stammen aus beschädigten Dateien und gelten als nicht vertrauenswürdig;
 * jede Funktion prüft deshalb ihre Grenzen selbst.
 *
 *   rk_inflate        Deflate-Strom mit Lücken entpacken, Wiedereinstieg nach jeder Lücke suchen
 *   rk_jpeg_decode    Baseline-JPEG mit Lücken in Koeffizienten zerlegen
 *   rk_jpeg_encode    Koeffizienten verlustfrei als JPEG-Scan schreiben (optimale Huffman-Tabellen)
 *   rk_png_unfilter   PNG-Zeilenfilter mit teilweise unbekannten Rohbytes rückgängig machen
 *   rk_png_row_above  Zeile über einer bekannten Zeile berechnen (Umkehrung der Filter 2, 3, 4)
 *   rk_png_price      Kosten eines Bildausschnitts nach dem gelernten Bildmodell
 *   rk_png_base       verlorene Zeile so bestimmen, dass die folgenden Zeilen das wahrscheinlichste Bild ergeben
 *   rk_png_fill       Zeilen fortrechnen und verlorene Roh- und Filterbytes nach dem Modell bestimmen
 *   rk_packbits_*     PackBits (Photoshop) lesen und Zeilengrenzen finden
 *   rk_find_patterns  viele 16-Byte-Muster in einem Speicherbereich suchen
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define API __attribute__((visibility("default")))
#define VERSION 28

API int rk_version(void) {
    return VERSION;
}
API void rk_free(void *p) {
    free(p);
}

/* ------------------------------------------------------------------ Deflate mit Lücken */

typedef struct {
    int16_t sym[1 << 15];
    uint8_t len[1 << 15];
} huff;

typedef struct {
    int64_t start_bit, end_bit; /* Lage im gepackten Strom */
    int64_t count; /* Anzahl Werte */
    int64_t kind; /* 0 Anfang, 1 Rest des unterbrochenen Blocks, 2 neuer Block, 3 wie 1 ohne Bestätigung,
                                     4 schließt lückenlos an den vorigen Abschnitt an, 9 verloren */
    int32_t *values; /* 0..255 bekannt, negativ: Verweis auf Byte (-w) vor Abschnittsbeginn */
} rk_segment;

typedef struct {
    const uint8_t *data;
    int64_t bytes, bits;
    huff lit, dist, try_lit, try_dist, code, fixed_lit, fixed_dist;
} inflater;

typedef struct {
    int32_t *v;
    int64_t n, cap, max;
} output;

static const uint16_t LEN_BASE[29] = {3,  4,  5,  6,  7,  8,  9,  10, 11,  13,  15,  17,  19,  23, 27,
                                      31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258};
static const uint8_t LEN_EXTRA[29] = {0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2,
                                      2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0};
static const uint16_t DIST_BASE[30] = {1,    2,    3,    4,    5,    7,    9,    13,    17,    25,
                                       33,   49,   65,   97,   129,  193,  257,  385,   513,   769,
                                       1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577};
static const uint8_t DIST_EXTRA[30] = {0, 0, 0, 0, 1, 1, 2, 2,  3,  3,  4,  4,  5,  5,  6,
                                       6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13};

static inline uint32_t peek(const inflater *s, int64_t bit) {
    int64_t b = bit >> 3;
    uint32_t v = 0;
    if (b + 4 <= s->bytes) {
        memcpy(&v, s->data + b, 4);
    } else {
        for (int i = 0; i < 4; i++) {
            if (b + i < s->bytes) {
                v |= (uint32_t)s->data[b + i] << (8 * i);
            }
        }
    }
    return v >> (bit & 7);
}
static inline uint32_t take(const inflater *s, int64_t *bit, int n) {
    uint32_t v = peek(s, *bit) & ((1u << n) - 1);
    *bit += n;
    return v;
}

/* Direkttabelle aus Codelängen; nur vollständige Codes (bei Distanzen auch ein einzelner Code). */
static int build(huff *h, const uint8_t *len, int n, int is_dist) {
    int count[16] = {0}, next[16], space = 0, code = 0;
    for (int i = 0; i < n; i++) {
        if (len[i] > 15) {
            return 0;
        }
        count[len[i]]++;
    }
    int used = n - count[0];
    count[0] = 0;
    for (int i = 1; i < 16; i++) {
        space += count[i] << (15 - i);
        code = (code + count[i - 1]) << 1;
        next[i] = code;
    }
    if (space > 1 << 15 || (space < 1 << 15 && !(is_dist && used <= 1))) {
        return 0;
    }
    memset(h->len, 0, sizeof h->len);
    for (int i = 0; i < n; i++) {
        int l = len[i];
        if (!l) {
            continue;
        }
        int c = next[l]++, r = 0;
        for (int j = 0; j < l; j++) {
            r |= ((c >> j) & 1) << (l - 1 - j);
        }
        for (int j = r; j < 1 << 15; j += 1 << l) {
            h->sym[j] = (int16_t)i;
            h->len[j] = (uint8_t)l;
        }
    }
    return 1;
}

static int put(output *o, int32_t v) {
    if (o->n == o->cap) {
        int64_t cap = o->cap ? o->cap * 2 : 65536;
        if (cap > o->max) {
            cap = o->max;
        }
        if (cap <= o->n) {
            return 0;
        }
        int32_t *p = realloc(o->v, (size_t)cap * 4);
        if (!p) {
            return 0;
        }
        o->v = p;
        o->cap = cap;
    }
    o->v[o->n++] = v;
    return 1;
}

/* Kopf eines dynamischen Blocks (hinter den 3 Kopfbits) */
static int dynamic_header(inflater *s, int64_t *bit, int64_t limit, huff *lit, huff *dist) {
    static const uint8_t order[19] = {16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15};
    uint8_t cl[19] = {0}, len[320] = {0};
    if (*bit + 14 > limit) {
        return 0;
    }
    int nl = (int)take(s, bit, 5) + 257, nd = (int)take(s, bit, 5) + 1, nc = (int)take(s, bit, 4) + 4, space = 0;
    if (nl > 286 || nd > 30) {
        return 0;
    }
    for (int i = 0; i < nc; i++) {
        cl[order[i]] = (uint8_t)take(s, bit, 3);
        if (cl[order[i]]) {
            space += 128 >> cl[order[i]];
        }
    }
    if (space != 128 || !build(&s->code, cl, 19, 0)) {
        return 0;
    }
    for (int i = 0; i < nl + nd;) {
        if (*bit >= limit) {
            return 0;
        }
        int q = (int)(peek(s, *bit) & 32767), sym = s->code.sym[q];
        if (!s->code.len[q]) {
            return 0;
        }
        *bit += s->code.len[q];
        if (sym < 16) {
            len[i++] = (uint8_t)sym;
            continue;
        }
        int rep, val = 0;
        if (sym == 16) {
            if (!i) {
                return 0;
            }
            val = len[i - 1];
            rep = 3 + (int)take(s, bit, 2);
        } else if (sym == 17) {
            rep = 3 + (int)take(s, bit, 3);
        } else {
            rep = 11 + (int)take(s, bit, 7);
        }
        if (i + rep > nl + nd) {
            return 0;
        }
        while (rep--) {
            len[i++] = (uint8_t)val;
        }
    }
    return *bit <= limit && len[256] && build(lit, len, nl, 0) && build(dist, len + nl, nd, 1);
}

enum { BAD = 0, END_OF_BLOCK = 1, HIT_LIMIT = 2 };

/* Symbole bis Blockende/Grenze. votes: zählt besuchte Symbolgrenzen (für die Synchronisation). */
static int symbols(const inflater *s, int64_t *bit, int64_t limit, const huff *lit, const huff *dist, output *o,
                   uint8_t *votes, int64_t vote_base, int64_t vote_n) {
    for (;;) {
        int64_t p = *bit;
        if (votes && p >= vote_base) {
            if (p - vote_base >= vote_n) {
                return HIT_LIMIT;
            }
            votes[p - vote_base]++;
        }
        int q = (int)(peek(s, p) & 32767), sym = lit->sym[q];
        if (!lit->len[q]) {
            return BAD;
        }
        p += lit->len[q];
        if (p > limit) {
            return HIT_LIMIT;
        }
        if (sym < 256) {
            if (o && !put(o, sym)) {
                return BAD;
            }
            *bit = p;
            continue;
        }
        if (sym == 256) {
            *bit = p;
            return END_OF_BLOCK;
        }
        sym -= 257;
        if (sym > 28) {
            return BAD;
        }
        if (p + LEN_EXTRA[sym] > limit) {
            return HIT_LIMIT;
        }
        int n = LEN_BASE[sym] + (int)take(s, &p, LEN_EXTRA[sym]);
        q = (int)(peek(s, p) & 32767);
        if (!dist->len[q]) {
            return BAD;
        }
        int d = dist->sym[q];
        p += dist->len[q];
        if (d > 29) {
            return BAD;
        }
        if (p + DIST_EXTRA[d] > limit) {
            return HIT_LIMIT;
        }
        int64_t back = DIST_BASE[d] + (int64_t)take(s, &p, DIST_EXTRA[d]);
        if (o) {
            for (int i = 0; i < n; i++) {
                int64_t r = o->n - back;
                if (!put(o, r >= 0 ? o->v[r] : (int32_t)r)) {
                    return BAD;
                }
            }
        }
        *bit = p;
    }
}

static int stored_block(const inflater *s, int64_t *bit, int64_t limit, output *o) {
    int64_t p = (*bit + 7) & ~(int64_t)7;
    if (p + 32 > limit) {
        return HIT_LIMIT;
    }
    uint32_t n = take(s, &p, 16), m = take(s, &p, 16);
    if ((n ^ m) != 65535) {
        return BAD;
    }
    for (uint32_t i = 0; i < n; i++) {
        if (p + 8 > limit) {
            *bit = p;
            return HIT_LIMIT;
        }
        int v = (int)take(s, &p, 8);
        if (o && !put(o, v)) {
            return BAD;
        }
    }
    *bit = p;
    return END_OF_BLOCK;
}

/* Folgen ab bit gültige Blöcke? 0 nein, 1 plausibel, 2 sicher */
static int plausible(inflater *s, int64_t bit, int64_t limit, int depth, int64_t end) {
    while (depth--) {
        if (bit >= end - 7) {
            return 2;
        }
        if (bit + 3 > limit) {
            return 1;
        }
        int fin = (int)take(s, &bit, 1), type = (int)take(s, &bit, 2), r;
        if (type == 3) {
            return 0;
        }
        if (type == 0) {
            r = stored_block(s, &bit, limit, 0);
        } else if (type == 2) {
            int64_t h = bit;
            if (!dynamic_header(s, &bit, limit, &s->try_lit, &s->try_dist)) {
                return limit - h < 1200 && limit < end;
            }
            int64_t b0 = bit;
            r = symbols(s, &bit, limit, &s->try_lit, &s->try_dist, 0, 0, 0, 0);
            if (r == HIT_LIMIT && bit - b0 < 60) {
                return 1;
            }
        } else {
            r = symbols(s, &bit, limit, &s->fixed_lit, &s->fixed_dist, 0, 0, 0, 0);
        }
        if (r == BAD) {
            return 0;
        }
        if (r == HIT_LIMIT) {
            return 1;
        }
        if (fin) {
            return bit >= end - 80 ? 2 : 0;
        }
    }
    return 2;
}

static int add_segment(rk_segment **list, int *n, int *cap, rk_segment seg) {
    if (*n == *cap) {
        int c = *cap ? *cap * 2 : 16;
        rk_segment *p = realloc(*list, (size_t)c * sizeof *p);
        if (!p) {
            return 0;
        }
        *list = p;
        *cap = c;
    }
    (*list)[(*n)++] = seg;
    return 1;
}

API void rk_free_segments(rk_segment *s, int n) {
    for (int i = 0; i < n; i++) {
        free(s[i].values);
    }
    free(s);
}

/*
 * gaps: ngaps Paare (Anfang, Ende) in Bytes, aufsteigend. max_values begrenzt die Ausgabe je Abschnitt.
 * Rückgabe: Anzahl Abschnitte oder -1 bei Speichermangel.
 */
API int rk_inflate(const uint8_t *data, int64_t bytes, int64_t start_bit, const int64_t *gaps, int ngaps,
                   int64_t max_values, rk_segment **out) {
    enum { VOTES = 60000 };
    inflater *s = malloc(sizeof *s);
    uint8_t *votes = malloc(VOTES);
    rk_segment *list = 0;
    int n = 0, cap = 0;
    if (!s || !votes) {
        free(s);
        free(votes);
        return -1;
    }
    s->data = data;
    s->bytes = bytes;
    s->bits = bytes * 8;
    uint8_t fl[288];
    for (int i = 0; i < 288; i++) {
        fl[i] = i < 144 ? 8 : i < 256 ? 9 : i < 280 ? 7 : 8;
    }
    build(&s->fixed_lit, fl, 288, 0);
    for (int i = 0; i < 32; i++) {
        fl[i] = 5;
    }
    build(&s->fixed_dist, fl, 32, 0);
    int64_t bit = start_bit, end = s->bits;
    int g = 0, in_block = 0, kind = 0;
    const huff *cl = 0, *cd = 0;
    while (g < ngaps && gaps[2 * g] * 8 <= bit) {
        if (gaps[2 * g + 1] * 8 > bit) {
            bit = gaps[2 * g + 1] * 8;
        }
        g++;
    }
    if (bit != start_bit) {
        kind = 9;
    }
    int resync = kind == 9;
    for (;;) {
        int64_t limit = g < ngaps ? gaps[2 * g] * 8 : end;
        if (resync) { /* Wiedereinstieg ab bit suchen */
            int found = 0;
            int64_t from = bit;
            if (cl) { /* a) gleicher Block: Codes synchronisieren sich selbst */
                memset(votes, 0, VOTES);
                for (int k = 0; k < 64; k++) {
                    int64_t q = from + k;
                    symbols(s, &q, limit, cl, cd, 0, votes, from, VOTES);
                }
                for (int64_t i = 0; i < VOTES - 1000 && !found; i++) {
                    if (votes[i] < 56) {
                        continue;
                    }
                    int64_t q = from + i;
                    int r = symbols(s, &q, limit, cl, cd, 0, 0, 0, 0);
                    int ok = r == END_OF_BLOCK                   ? plausible(s, q, limit, 2, end)
                             : r == HIT_LIMIT && q - from > 3000 ? 3
                                                                 : 0;
                    if (ok) {
                        bit = from + i;
                        in_block = 1;
                        kind = ok == 3 ? 3 : 1;
                        found = 1;
                    }
                    break;
                }
            }
            if (!found) { /* b) nächsten gültigen Blockkopf suchen */
                for (int64_t p = from; p < limit - 200; p++) {
                    uint32_t head = peek(s, p);
                    if (((head >> 1) & 3) != 2) {
                        continue;
                    }
                    int64_t q = p + 3;
                    if (!dynamic_header(s, &q, limit, &s->try_lit, &s->try_dist)) {
                        continue;
                    }
                    int64_t b0 = q;
                    int r = symbols(s, &q, limit, &s->try_lit, &s->try_dist, 0, 0, 0, 0);
                    if (r == BAD || (r == HIT_LIMIT && q - b0 < 400)) {
                        continue;
                    }
                    if (r == END_OF_BLOCK && !(head & 1) && !plausible(s, q, limit, 1, end)) {
                        continue;
                    }
                    if (r == END_OF_BLOCK && (head & 1) && q < end - 80) {
                        continue;
                    }
                    bit = p;
                    in_block = 0;
                    kind = 2;
                    found = 1;
                    break;
                }
            }
            if (!found) {
                rk_segment lost = {from, limit, 0, 9, 0};
                if (!add_segment(&list, &n, &cap, lost)) {
                    goto oom;
                }
                cl = 0;
                in_block = 0;
                if (g >= ngaps) {
                    break;
                }
                bit = gaps[2 * g + 1] * 8;
                g++;
                continue;
            }
        }
        output o = {0, 0, 0, max_values};
        int64_t begin = bit;
        int st = END_OF_BLOCK, fin = 0, split = in_block, done = 0;
        while (bit < limit) {
            if (!in_block) {
                if (bit + 3 > limit) {
                    st = HIT_LIMIT;
                    cl = 0;
                    break;
                }
                fin = (int)take(s, &bit, 1);
                int type = (int)take(s, &bit, 2);
                if (type == 0) {
                    st = stored_block(s, &bit, limit, &o);
                    cl = 0;
                    if (st != END_OF_BLOCK || fin) {
                        break;
                    }
                    continue;
                }
                if (type == 3) {
                    st = BAD;
                    break;
                }
                if (type == 1) {
                    cl = &s->fixed_lit;
                    cd = &s->fixed_dist;
                } else {
                    if (!dynamic_header(s, &bit, limit, &s->lit, &s->dist)) {
                        st = bit > limit - 3000 ? HIT_LIMIT : BAD;
                        cl = 0;
                        break;
                    }
                    cl = &s->lit;
                    cd = &s->dist;
                }
            }
            in_block = 0;
            st = symbols(s, &bit, limit, cl, cd, &o, 0, 0, 0);
            if (st != END_OF_BLOCK || fin) {
                break;
            }
            if (split) {
                done = 1;
                break;
            } /* nur dieser Block hängt von der alten Tabelle ab */
        }
        rk_segment seg = {begin, bit, o.n, kind, o.v};
        if (!add_segment(&list, &n, &cap, seg)) {
            free(o.v);
            goto oom;
        }
        if (fin && st == END_OF_BLOCK) {
            break;
        }
        if (done) {
            kind = 4;
            resync = 0;
            continue;
        }
        if (g >= ngaps) {
            break;
        }
        bit = gaps[2 * g + 1] * 8;
        g++;
        resync = 1;
        in_block = 0;
    }
    free(s);
    free(votes);
    *out = list;
    return n;
oom:
    rk_free_segments(list, n);
    free(s);
    free(votes);
    return -1;
}

/* ------------------------------------------------------------------ JPEG */

typedef struct {
    uint8_t len[65536], sym[65536];
} jhuff;
typedef struct {
    int64_t kind; /* 0 synchron, 1 nach Lücke eingestiegen */
    int64_t marker; /* Kennung davor: -1 Scananfang, 0..7 RSTn, -2 Lücke */
    int64_t blocks, phase;
    int64_t end; /* -1 Lücke/Datenende, 0..7 RSTn, 99 Bildende */
    int16_t *coef; /* blocks * 64 Werte, natürliche Ordnung, DC aufsummiert */
} rk_jchunk;

typedef struct {
    jhuff dc[4], ac[4];
    int per_mcu, comp[24], td[4], ta[4];
    uint8_t *u;
    int64_t n;
} jdec;

static const uint8_t ZIGZAG[64] = {0,  1,  8,  16, 9,  2,  3,  10, 17, 24, 32, 25, 18, 11, 4,  5,
                                   12, 19, 26, 33, 40, 48, 41, 34, 27, 20, 13, 6,  7,  14, 21, 28,
                                   35, 42, 49, 56, 57, 50, 43, 36, 29, 22, 15, 23, 30, 37, 44, 51,
                                   58, 59, 52, 45, 38, 31, 39, 46, 53, 60, 61, 54, 47, 55, 62, 63};

static inline uint32_t jpeek(const jdec *j, int64_t bit) {
    int64_t b = bit >> 3;
    uint64_t v = 0;
    for (int i = 0; i < 5; i++) {
        v = v << 8 | (b + i < j->n ? j->u[b + i] : 0xFF);
    }
    return (uint32_t)(v >> (8 - (bit & 7)));
}
static inline int extend(int v, int s) {
    return v < 1 << (s - 1) ? v - (1 << s) + 1 : v;
}

/* Ein 8x8-Block: 1 ok, 0 Fehler, 2 Datenende */
static int jblock(const jdec *j, int64_t *bit, int c, int16_t *o, int *dc) {
    int64_t q = *bit, end = j->n * 8;
    if (o) {
        memset(o, 0, 128);
    }
    uint32_t w = jpeek(j, q);
    int l = j->dc[j->td[c]].len[w >> 16];
    if (!l) {
        return q + 16 > end ? 2 : 0;
    }
    int s = j->dc[j->td[c]].sym[w >> 16];
    q += l;
    if (s > 11) {
        return 0;
    }
    if (q + s > end) {
        return 2;
    }
    int v = 0;
    if (s) {
        v = extend((int)(jpeek(j, q) >> (32 - s)), s);
        q += s;
    }
    *dc = v;
    for (int k = 1; k < 64;) {
        w = jpeek(j, q);
        l = j->ac[j->ta[c]].len[w >> 16];
        if (!l) {
            return q + 16 > end ? 2 : 0;
        }
        int rs = j->ac[j->ta[c]].sym[w >> 16], r = rs >> 4;
        s = rs & 15;
        q += l;
        if (q > end) {
            return 2;
        }
        if (!s) {
            if (r == 15) {
                k += 16;
                if (k > 64) {
                    return 0;
                }
                continue;
            }
            if (r) {
                return 0;
            }
            break;
        }
        k += r;
        if (k > 63 || s > 10) {
            return 0;
        }
        if (q + s > end) {
            return 2;
        }
        int x = extend((int)(jpeek(j, q) >> (32 - s)), s);
        q += s;
        if (o) {
            o[ZIGZAG[k]] = (int16_t)x;
        }
        k++;
    }
    if (q > end) {
        return 2;
    }
    *bit = q;
    return 1;
}

static int jemit(jdec *j, int64_t bit, int phase, rk_jchunk *c, int64_t max_blocks) {
    int64_t cap = 256, n = 0;
    int16_t *o = malloc((size_t)cap * 128);
    int dc[4] = {0}, d;
    if (!o) {
        return 0;
    }
    c->phase = phase;
    while (n < max_blocks) {
        if (n == cap) {
            cap *= 2;
            int16_t *p = realloc(o, (size_t)cap * 128);
            if (!p) {
                free(o);
                return 0;
            }
            o = p;
        }
        int k = j->comp[phase];
        if (jblock(j, &bit, k, o + n * 64, &d) != 1) {
            break;
        }
        dc[k] += d;
        o[n * 64] = (int16_t)(dc[k] > 32767 ? 32767 : dc[k] < -32768 ? -32768 : dc[k]);
        n++;
        phase = (phase + 1) % j->per_mcu;
    }
    c->blocks = n;
    c->coef = o;
    return 1;
}

/* Einstieg nach einer Lücke: alle Bitlagen und Blockphasen verfolgen, bis sie zusammenlaufen.
 * Das geschieht fast immer in den ersten paar Tausend Bits. Gemerkt werden die besuchten Stellen deshalb nur in einem Fenster am Anfang;
 * die wenigen Wege, die darüber hinausführen, werden einzeln bis zum Ende geprüft. Für alle Stellen wären es bei einem Foto mit 20 MB
 * fast 4 GB Arbeitsspeicher. */
#define WINDOW_BITS (1 << 19)
static int jsync(jdec *j, int64_t *bit, int *phase) {
    int64_t total = j->n * 8 + 1, window = total < WINDOW_BITS ? total : WINDOW_BITS,
            span = j->n * 8 < 6000 ? j->n * 8 : 6000;
    int B = j->per_mcu, np = 0;
    int64_t cap = span * B + 2;
    int32_t *seen = calloc((size_t)(window * B), 4);
    int *root = malloc((size_t)cap * sizeof *root), *vote = calloc((size_t)cap, sizeof *vote),
        *how = calloc((size_t)cap, sizeof *how);
    int64_t *start = malloc((size_t)cap * 8), *len = calloc((size_t)cap, 8);
    int best = 0;
    if (!seen || !root || !vote || !how || !start || !len) {
        goto done;
    }
    for (int64_t s = 0; s < span; s++) {
        for (int ph = 0; ph < B; ph++) {
            int64_t q = s, n = 0;
            int x = ph, dc, r;
            if (seen[q * B + x]) {
                continue;
            }
            np++;
            root[np] = np;
            start[np] = s * B + ph;
            for (;;) {
                if (q < window) {
                    int64_t k = q * B + x;
                    if (seen[k]) {
                        int w = seen[k];
                        while (root[w] != w) {
                            w = root[w];
                        }
                        root[np] = w;
                        if (n < 400) {
                            vote[w]++;
                        }
                        r = 3;
                        break;
                    }
                    seen[k] = np;
                }
                r = jblock(j, &q, j->comp[x], 0, &dc);
                if (r != 1) {
                    break;
                }
                x = (x + 1) % B;
                n++;
            }
            if (r != 3) {
                how[np] = r;
                len[np] = n;
            }
        }
    }
    for (int i = 1; i <= np; i++) {
        if (root[i] == i && how[i] == 2 && len[i] > 2 && (!best || vote[i] * 4 + len[i] > vote[best] * 4 + len[best])) {
            best = i;
        }
    }
    if (best) { /* bis zum nächsten MCU-Anfang vorrücken */
        int64_t q = start[best] / B;
        int x = (int)(start[best] % B), dc;
        while (x) {
            if (jblock(j, &q, j->comp[x], 0, &dc) != 1) {
                break;
            }
            x = (x + 1) % B;
        }
        *bit = q;
        *phase = x;
    }
done:
    free(seen);
    free(root);
    free(vote);
    free(how);
    free(start);
    free(len);
    return best != 0;
}

API void rk_free_jchunks(rk_jchunk *c, int n) {
    for (int i = 0; i < n; i++) {
        free(c[i].coef);
    }
    free(c);
}

/*
 * tables: 8 Tabellen zu 16 + 256 Bytes (DC0..3, AC0..3; Codeanzahl je Länge, dann Symbole).
 * comp/td/ta: Komponente je Block einer MCU und Tabellen je Komponente. gaps relativ zu data.
 */
API int rk_jpeg_decode(const uint8_t *data, int64_t bytes, const uint8_t *tables, const int32_t *comp, int per_mcu,
                       const int32_t *td, const int32_t *ta, const int64_t *gaps, int ngaps, int64_t max_blocks,
                       rk_jchunk **out) {
    if (per_mcu < 1 || per_mcu > 24) {
        return -2;
    }
    jdec *j = calloc(1, sizeof *j);
    rk_jchunk *list = 0;
    int n = 0, cap = 0;
    if (!j) {
        return -1;
    }
    j->u = malloc((size_t)bytes + 8);
    if (!j->u) {
        free(j);
        return -1;
    }
    j->per_mcu = per_mcu;
    for (int i = 0; i < per_mcu; i++) {
        j->comp[i] = comp[i] & 3;
    }
    for (int i = 0; i < 4; i++) {
        j->td[i] = td[i] & 3;
        j->ta[i] = ta[i] & 3;
    }
    for (int t = 0; t < 8; t++) {
        jhuff *h = t < 4 ? &j->dc[t] : &j->ac[t - 4];
        const uint8_t *s = tables + t * 272;
        int code = 0, k = 16;
        for (int l = 1; l < 17; l++) {
            for (int i = 0; i < s[l - 1] && k < 272; i++, code++, k++) {
                for (int x = 0; x < 1 << (16 - l); x++) {
                    int v = (code << (16 - l)) + x;
                    if (v < 65536) {
                        h->len[v] = (uint8_t)l;
                        h->sym[v] = s[k];
                    }
                }
            }
            code <<= 1;
        }
    }
    int64_t p = 0;
    int g = 0, synced = 1;
    int64_t marker = -1;
    while (p < bytes) {
        int64_t stop = g < ngaps ? gaps[2 * g] : bytes;
        if (p >= stop && g < ngaps) {
            p = gaps[2 * g + 1];
            g++;
            synced = 0;
            marker = -2;
            continue;
        }
        j->n = 0;
        int64_t ended = -1;
        while (p < stop) {
            uint8_t b = data[p];
            if (b != 0xFF) {
                j->u[j->n++] = b;
                p++;
                continue;
            }
            if (p + 1 >= stop) {
                p++;
                break;
            }
            uint8_t m = data[p + 1];
            if (m == 0) {
                j->u[j->n++] = 0xFF;
                p += 2;
            } else if (m >= 0xD0 && m <= 0xD7) {
                ended = m - 0xD0;
                p += 2;
                break;
            } else if (m == 0xD9) {
                ended = 99;
                p = bytes;
                break;
            } else {
                p += m == 0xFF ? 1 : 2;
            }
        }
        rk_jchunk c = {synced ? 0 : 1, marker, 0, 0, ended, 0};
        int64_t bit = 0;
        int phase = 0, ok = synced ? 1 : j->n > 24 && jsync(j, &bit, &phase);
        if (ok) {
            if (!jemit(j, bit, phase, &c, max_blocks)) {
                goto oom;
            }
            if (n == cap) {
                int k = cap ? cap * 2 : 32;
                rk_jchunk *q = realloc(list, (size_t)k * sizeof *q);
                if (!q) {
                    free(c.coef);
                    goto oom;
                }
                list = q;
                cap = k;
            }
            list[n++] = c;
        }
        if (ended >= 0 && ended < 8) {
            marker = ended;
            synced = 1;
        } else if (ended == 99) {
            break;
        } else if (g >= ngaps) {
            break;
        }
    }
    free(j->u);
    free(j);
    *out = list;
    return n;
oom:
    rk_free_jchunks(list, n);
    free(j->u);
    free(j);
    return -1;
}

/* Optimale Huffman-Codelängen (JPEG Anhang K.2), höchstens 16 Bit, Code aus lauter Einsen bleibt frei. */
static void optimal(const int64_t *freq_in, uint8_t bits[17], uint8_t vals[256], int *nvals) {
    int64_t freq[257];
    int size[257] = {0}, other[257], count[33] = {0};
    for (int i = 0; i < 256; i++) {
        freq[i] = freq_in[i];
    }
    freq[256] = 1;
    for (int i = 0; i < 257; i++) {
        other[i] = -1;
    }
    for (;;) {
        int a = -1, b = -1;
        int64_t v = INT64_MAX;
        for (int i = 0; i < 257; i++) {
            if (freq[i] && freq[i] <= v) {
                v = freq[i];
                a = i;
            }
        }
        v = INT64_MAX;
        for (int i = 0; i < 257; i++) {
            if (freq[i] && freq[i] <= v && i != a) {
                v = freq[i];
                b = i;
            }
        }
        if (b < 0) {
            break;
        }
        freq[a] += freq[b];
        freq[b] = 0;
        size[a]++;
        while (other[a] >= 0) {
            a = other[a];
            size[a]++;
        }
        other[a] = b;
        size[b]++;
        while (other[b] >= 0) {
            b = other[b];
            size[b]++;
        }
    }
    for (int i = 0; i < 257; i++) {
        if (size[i]) {
            count[size[i] > 32 ? 32 : size[i]]++;
        }
    }
    for (int i = 32; i > 16; i--) {
        while (count[i] > 0) {
            int k = i - 2;
            while (!count[k]) {
                k--;
            }
            count[i] -= 2;
            count[i - 1]++;
            count[k + 1] += 2;
            count[k]--;
        }
    }
    int i = 16;
    while (i && !count[i]) {
        i--;
    }
    if (i) {
        count[i]--;
    }
    bits[0] = 0;
    for (int l = 1; l < 17; l++) {
        bits[l] = (uint8_t)count[l];
    }
    int p = 0;
    for (int l = 1; l <= 32; l++) {
        for (int v = 0; v < 256; v++) {
            if (size[v] == l) {
                vals[p++] = (uint8_t)v;
            }
        }
    }
    *nvals = p;
}
static inline int category(int v) {
    int a = v < 0 ? -v : v, s = 0;
    while (a) {
        a >>= 1;
        s++;
    }
    return s;
}
typedef struct {
    uint8_t *b;
    int64_t n, cap;
    uint64_t acc;
    int fill;
} bitw;
static int wbyte(bitw *w, int v) {
    if (w->n + 2 > w->cap) {
        int64_t c = w->cap * 2;
        uint8_t *p = realloc(w->b, (size_t)c);
        if (!p) {
            return 0;
        }
        w->b = p;
        w->cap = c;
    }
    w->b[w->n++] = (uint8_t)v;
    return 1;
}
static int wbits(bitw *w, uint32_t v, int n) {
    w->acc = w->acc << n | (v & ((1u << n) - 1));
    w->fill += n;
    while (w->fill >= 8) {
        int b = (int)(w->acc >> (w->fill - 8)) & 255;
        if (!wbyte(w, b) || (b == 255 && !wbyte(w, 0))) {
            return 0;
        }
        w->fill -= 8;
    }
    return 1;
}

/*
 * coef: mcus * per_mcu * 64 (natürliche Ordnung, DC absolut). table[k]: Tabellensatz (0/1) der Komponente k.
 * Ausgabe: DHT-Segmente (dht, dht_len) und der fertige Scan inklusive Bildende-Marke. Rückgabe Scanlänge oder -1.
 */
API int64_t rk_jpeg_encode(const int16_t *coef, int64_t mcus, const int32_t *comp, int per_mcu, const int32_t *table,
                           uint8_t *dht, int *dht_len, uint8_t **scan) {
    int64_t (*freq)[256] = calloc(4, sizeof *freq);
    uint16_t code[4][256] = {{0}};
    uint8_t len[4][256] = {{0}};
    bitw w = {malloc(1 << 20), 0, 1 << 20, 0, 0};
    if (!freq || !w.b) {
        free(freq);
        free(w.b);
        return -1;
    }
    for (int pass = 0; pass < 2; pass++) {
        int pred[4] = {0};
        for (int64_t m = 0; m < mcus; m++) {
            for (int k = 0; k < per_mcu; k++) {
                const int16_t *c = coef + (m * per_mcu + k) * 64;
                int q = comp[k] & 3, t = table[q] & 1, d = c[0] - pred[q], s = category(d), run = 0;
                pred[q] = c[0];
                if (s > 11) {
                    s = 11;
                    d = d < 0 ? -2047 : 2047;
                    pred[q] = c[0];
                }
                if (!pass) {
                    freq[t][s]++;
                } else if (!wbits(&w, code[t][s], len[t][s]) || (s && !wbits(&w, (uint32_t)(d < 0 ? d - 1 : d), s))) {
                    goto fail;
                }
                for (int i = 1; i < 64; i++) {
                    int v = c[ZIGZAG[i]];
                    if (!v) {
                        run++;
                        continue;
                    }
                    while (run > 15) {
                        if (!pass) {
                            freq[2 + t][0xF0]++;
                        } else if (!wbits(&w, code[2 + t][0xF0], len[2 + t][0xF0])) {
                            goto fail;
                        }
                        run -= 16;
                    }
                    s = category(v);
                    if (s > 10) {
                        s = 10;
                        v = v < 0 ? -1023 : 1023;
                    }
                    int rs = run << 4 | s;
                    if (!pass) {
                        freq[2 + t][rs]++;
                    } else if (!wbits(&w, code[2 + t][rs], len[2 + t][rs]) ||
                               !wbits(&w, (uint32_t)(v < 0 ? v - 1 : v), s)) {
                        goto fail;
                    }
                    run = 0;
                }
                if (run) {
                    if (!pass) {
                        freq[2 + t][0]++;
                    } else if (!wbits(&w, code[2 + t][0], len[2 + t][0])) {
                        goto fail;
                    }
                }
            }
        }
        if (!pass) {
            int o = 0;
            for (int t = 0; t < 4; t++) {
                uint8_t bits[17], vals[256];
                int nv, any = 0;
                for (int i = 0; i < 256; i++) {
                    any |= freq[t][i] > 0;
                }
                if (!any) {
                    continue;
                }
                optimal(freq[t], bits, vals, &nv);
                int l = 2 + 1 + 16 + nv;
                dht[o++] = 0xFF;
                dht[o++] = 0xC4;
                dht[o++] = (uint8_t)(l >> 8);
                dht[o++] = (uint8_t)l;
                dht[o++] = (uint8_t)((t >> 1) << 4 | (t & 1));
                memcpy(dht + o, bits + 1, 16);
                o += 16;
                memcpy(dht + o, vals, (size_t)nv);
                o += nv;
                int c = 0, p = 0;
                for (int b = 1; b < 17; b++) {
                    for (int i = 0; i < bits[b]; i++, p++) {
                        code[t][vals[p]] = (uint16_t)c++;
                        len[t][vals[p]] = (uint8_t)b;
                    }
                    c <<= 1;
                }
            }
            *dht_len = o;
        }
    }
    if (w.fill && !wbits(&w, 0x7F, 8 - w.fill)) {
        goto fail;
    }
    if (!wbyte(&w, 0xFF) || !wbyte(&w, 0xD9)) {
        goto fail;
    }
    free(freq);
    *scan = w.b;
    return w.n;
fail:
    free(freq);
    free(w.b);
    return -1;
}

/* ------------------------------------------------------------------ PNG-Zeilenfilter */

static inline int paeth(int a, int b, int c) {
    int p = a + b - c, x = abs(p - a), y = abs(p - b), z = abs(p - c);
    return x <= y && x <= z ? a : y <= z ? b : c;
}

static long match_run(const int32_t *r, const uint8_t *up, uint8_t *c, int w, int bpp, int f, int i, int left) {
    long score = 0;
    for (int n = 0; i < w && r[i] >= 0 && n < 400; i += bpp, n++) {
        int b = up[i], q = i >= bpp ? up[i - bpp] : 0,
            v = (r[i] + (f == 1   ? left
                         : f == 3 ? (left + b) >> 1
                                  : paeth(left, b, q))) &
                255,
            d = abs(v - b);
        c[i] = (uint8_t)v;
        score += d == 0 ? 4 : d < 4 ? 2 : d < 16 ? 0 : -2;
        left = v;
    }
    return score;
}

/*
 * raw: rows * stride Werte (Filterbyte + Rohbytes), negativ = unbekannt. fixed[y] != 0: Zeile y aus guess übernehmen.
 * image/known: rows * (stride - 1). Nach jeder unbekannten Strecke wird der Versatz so gewählt, dass die Fortsetzung
 * am besten zur Zeile darüber passt.
 */
API void rk_png_unfilter(const int32_t *raw, int rows, int stride, int bpp, uint8_t *image, uint8_t *known,
                         const uint8_t *fixed, const uint8_t *guess) {
    int w = stride - 1;
    uint8_t *zero = calloc((size_t)w, 1), *ones = malloc((size_t)w);
    if (!zero || !ones) {
        free(zero);
        free(ones);
        return;
    }
    memset(ones, 1, (size_t)w);
    for (int y = 0; y < rows; y++) {
        const int32_t *r = raw + (int64_t)y * stride;
        int f = r[0];
        r++;
        uint8_t *c = image + (int64_t)y * w, *o = known + (int64_t)y * w;
        const uint8_t *up = y ? c - w : zero, *ku = y ? o - w : ones;
        if (fixed && fixed[y]) {
            memcpy(c, guess + (int64_t)y * w, (size_t)w);
            memset(o, 0, (size_t)w);
            continue;
        }
        if (f < 0 || f > 4) {
            memcpy(c, up, (size_t)w);
            memset(o, 0, (size_t)w);
            continue;
        }
        if (f == 0 || f == 2) {
            for (int i = 0; i < w; i++) {
                if (r[i] < 0) {
                    c[i] = up[i];
                    o[i] = 0;
                } else {
                    c[i] = (uint8_t)(r[i] + (f ? up[i] : 0));
                    o[i] = f ? ku[i] : 1;
                }
            }
            continue;
        }
        for (int ch = 0; ch < bpp && ch < w; ch++) {
            for (int i = ch, left = 0, valid = 1; i < w;) {
                if (r[i] >= 0) {
                    int q = i >= bpp ? up[i - bpp] : 0, b = up[i];
                    c[i] = (uint8_t)(r[i] + (f == 1 ? left : f == 3 ? (left + b) >> 1 : paeth(left, b, q)));
                    valid = valid && (f == 1 || (ku[i] && (f == 3 || i < bpp || ku[i - bpp])));
                    o[i] = (uint8_t)valid;
                    left = c[i];
                    i += bpp;
                    continue;
                }
                int s = i;
                while (i < w && r[i] < 0) {
                    c[i] = up[i];
                    o[i] = 0;
                    i += bpp;
                }
                valid = 0;
                if (i >= w) {
                    break;
                }
                int cand[8], n = 0, best = up[i - bpp];
                long bs = match_run(r, up, c, w, bpp, f, i, best) + 3;
                cand[n++] = s >= bpp ? c[s - bpp] : 0;
                cand[n++] = 255;
                cand[n++] = 0;
                if (f == 1) {
                    int hist[256] = {0}, a = 0, m = 0;
                    for (int j = i, k = 0; j < w && r[j] >= 0 && k < 400; j += bpp, k++) {
                        a = (a + r[j]) & 255;
                        hist[(up[j] - a) & 255]++;
                    }
                    for (int j = 1; j < 256; j++) {
                        if (hist[j] > hist[m]) {
                            m = j;
                        }
                    }
                    cand[n++] = m;
                } else {
                    for (int j = i, k = 0; j < w && r[j] >= 0 && k < 3; j += bpp, k++) {
                        cand[n++] = (up[j] - r[j]) & 255;
                    }
                }
                for (int k = 0; k < n; k++) {
                    long t = match_run(r, up, c, w, bpp, f, i, cand[k]);
                    if (t > bs) {
                        bs = t;
                        best = cand[k];
                    }
                }
                c[i - bpp] = (uint8_t)best;
                left = best;
            }
        }
    }
    free(zero);
    free(ones);
}

/* Bildmodell: Wahrscheinlichkeit eines Farbwerts v aus seinen Nachbarn, gelernt am heilen Teil desselben Bildes.
 * Mischung aus fünf Vorhersagen (links, oben, Verlauf, Sprung des vorigen Farbkanals gegen links/oben), Farbhäufigkeit
 * und Zufall; die Gewichte hängen davon ab, welche Nachbarn gleich sind. Tabellen: siehe repair/png.py, Model. */
#define CONTEXTS 9
#define EXPERTS 5
#define CONTEXT_SIZE (EXPERTS * 1024 + 256)
typedef struct {
    int a, b, c, p, pa, pb;
} around; /* links, oben, links oben; voriger Kanal: hier, links, oben */

static inline float log2f_fast(float x) {
    union {
        float f;
        uint32_t i;
    } u = {x};
    float e = (float)((int)(u.i >> 23) - 127);
    u.i = (u.i & 0x7FFFFF) | 0x3F800000;
    float m = u.f;
    return e + (-0.33582878f * m + 2.0f) * m - 1.65871022f;
}
static inline const float *context(const float *model, const around *n, int ch) {
    int k = ch             ? 5 + (n->p == n->pa) + 2 * (n->p == n->pb)
            : n->a == n->c ? (n->b == n->c ? 0 : 1)
            : n->b == n->c ? 2
            : n->a == n->b ? 3
                           : 4;
    return model + (size_t)k * CONTEXT_SIZE;
}
static inline float chance(const float *t, const around *n, int v) {
    float p = t[512 + v - n->a] + t[1024 + 512 + v - n->b] + t[EXPERTS * 1024 + v];
    int g = v - n->a - n->b + n->c, k = v - n->a - n->p + n->pa, l = v - n->b - n->p + n->pb;
    return p + t[2048 + 512 + g] + t[3072 + 512 + k] + t[4096 + 512 + l];
}
static inline float price(const float *model, const around *n, int ch, int v) {
    return -log2f_fast(chance(context(model, n, ch), n, v));
}

static inline int predict(int f, int a, int b, int c) {
    return f == 2 ? b : f == 3 ? (a + b) >> 1 : f == 4 ? paeth(a, b, c) : f == 1 ? a : 0;
}

/* Kosten (Bit) eines fertigen Bildausschnitts nach dem Modell */
API double rk_png_price(const float *model, const uint8_t *image, int rows, int w, int bpp) {
    double sum = 0;
    for (int y = 1; y < rows; y++) {
        for (int i = 0; i < w; i++) {
            const uint8_t *r = image + (size_t)y * w + i, *u = r - w;
            int ch = i % bpp, edge = i < bpp;
            around n = {edge ? u[0] : r[-bpp],
                        u[0],
                        edge ? u[0] : u[-bpp],
                        ch ? r[-1] : 0,
                        ch ? (edge ? u[-1] : r[-1 - bpp]) : 0,
                        ch ? u[-1] : 0};
            sum += price(model, &n, ch, *r);
        }
    }
    return sum;
}

/* Die Zeilen hinter einer Lücke bauen auf einer verlorenen Zeile auf. Gesucht ist die Zeile, mit der die folgenden n Zeilen
 * nach dem Modell am wahrscheinlichsten sind: Strahlsuche Byte für Byte über alle Farbkanäle gemeinsam. (Kanal für Kanal
 * genügt nicht: Ein einzelner Kanal verträgt fast jede Verschiebung, erst zusammen mit den anderen zeigt sich der Fehler.)
 * Wege mit (fast) gleichem Inhalt der letzten Bildspalte haben dieselbe Zukunft und werden zusammengefasst. Offen bleiben die
 * besten WIDEST Wege bis SLACK Bit hinter dem besten.
 * top/far: letzte Zeile vor der Lücke und Modell für deren Abstand (oder NULL); after: eigenständige Zeile darunter (oder NULL). */
#define MAX_DEPTH 256
#define WIDEST 40
#define SLACK 32.0f
#define MAX_BPP 8
typedef struct {
    float cost;
    uint16_t slot[MAX_BPP];
    uint64_t mark[MAX_BPP];
} way; /* letzte Spalte jedes Kanals: Platz im Vorrat und Prüfwert */
typedef struct {
    uint16_t parent;
    uint8_t value;
} step;
typedef struct {
    float cost;
    int id;
} rank;

/* Prüfwert der letzten Zeilen auf 4 Stufen genau: Fast gleiche Wege zählen als einer, damit verschiedene im Rennen bleiben. */
static inline uint64_t digest(const uint8_t *b, int n) {
    uint64_t v = 0x9E3779B97F4A7C15ull, k = 0;
    int m = n < 16 ? n : 16;
    b += n - m;
    if (m == 16) {
        uint64_t k2;
        memcpy(&k, b, 8);
        memcpy(&k2, b + 8, 8);
        k = (k & 0xFCFCFCFCFCFCFCFCull) ^ ((k2 & 0xFCFCFCFCFCFCFCFCull) >> 1) * 0x100000001B3ull;
    } else {
        for (int i = 0; i < m; i++) {
            k = (k ^ (b[i] >> 2)) * 0x100000001B3ull;
        }
    }
    v = (v ^ k) * 0xBF58476D1CE4E5B9ull;
    return v ^ v >> 31;
}

API double rk_png_base(const int32_t *raw, int n, int w, int bpp, const float *model, const uint8_t *top,
                       const float *far, const uint8_t *after, int opaque, uint8_t *out) {
    if (n > MAX_DEPTH) {
        n = MAX_DEPTH;
    }
    if (bpp > MAX_BPP || bpp < 1 || w < 1) {
        return -1;
    }
    size_t h = (size_t)n + 1, ring = (size_t)bpp * 2;
    double total = 0;
    static const uint8_t zero[MAX_DEPTH + 1];
    /* Vorrat: je Schritt WIDEST Spalten, gebraucht werden die letzten 2 * bpp Schritte; before: Vorgängerspalte im selben Kanal */
    uint8_t *pool = malloc(ring * WIDEST * h), *line = malloc(h);
    uint16_t *before = malloc(sizeof(uint16_t) * (size_t)bpp * WIDEST);
    way *now = malloc(sizeof(way) * WIDEST), *then = malloc(sizeof(way) * WIDEST);
    step *back = malloc(sizeof(step) * (size_t)w * WIDEST);
    rank live[WIDEST], next[WIDEST]; /* nach Kosten sortiert; id = Platz im Vorrat des Schritts */
    if (!pool || !line || !before || !now || !then || !back) {
        total = -1;
        goto done;
    }
    int have = 1;
    memset(now, 0, sizeof now[0]);
    live[0].cost = 0;
    live[0].id = 0;
    for (int i = 0; i < w; i++) {
        int x = i / bpp, ch = i % bpp, got = 0, solid = opaque && ch == bpp - 1;
        uint8_t *fresh = pool + (size_t)(i % (int)ring) * WIDEST * h; /* neue Spalten dieses Schritts */
        const uint8_t *same = pool + (size_t)((i + (int)ring - bpp) % (int)ring) * WIDEST * h,
                      *last = pool + (size_t)((i + (int)ring - 1) % (int)ring) * WIDEST * h,
                      *corner = pool + (size_t)((i + (int)ring - 1 - bpp) % (int)ring) * WIDEST * h;
        step *bk = back + (size_t)i * WIDEST;
        for (int s = 0; s < have; s++) {
            float cost = live[s].cost, limit = !got ? 1e30f
                                               : got == WIDEST && next[got - 1].cost < next[0].cost + SLACK
                                                   ? next[got - 1].cost
                                                   : next[0].cost + SLACK;
            if (cost >= limit) {
                break;
            }
            const way *st = now + live[s].id;
            const uint8_t *L = x ? same + st->slot[ch] * h : zero, *P = ch ? last + st->slot[ch - 1] * h : zero;
            const uint8_t *PL = ch ? (x ? corner + before[(size_t)(ch - 1) * WIDEST + st->slot[ch - 1]] * h : P) : zero;
            around near = {x ? L[0] : top ? top[i] : 255, 0, 0, P[0], PL[0], P[0]};
            near.b = near.c = near.a;
            const float *t = context(model, &near, ch);
            int hint[3] = {near.a, near.a, near.a};
            if (top) {
                near.b = top[i];
                near.c = x ? top[i - bpp] : top[i];
                near.pb = ch ? top[i - 1] : 0;
                t = context(far, &near, ch);
                hint[1] = top[i];
                hint[2] = (top[i] + near.a - near.c) & 255;
            }
            if (solid) {
                hint[0] = hint[1] = hint[2] = 255;
            }
            float start[256];
            for (int b = 0; b < 256; b++) {
                start[b] = chance(t, &near, b);
            }
            for (int b = 0; b < 256; b++) {
                start[b] = cost - log2f_fast(start[b]);
            }
            for (int q = -3; q < (solid ? -2 : 256);
                 q++) { /* vielversprechende Werte zuerst: Der Rest scheidet dann schnell aus */
                int b = q < 0 ? hint[q + 3] : q, up = b, y = 1, at, dup = -1;
                float c = start[b];
                if (c >= limit) {
                    continue;
                }
                if (q >= 0    ? (b == hint[0] || b == hint[1] || b == hint[2])
                    : q == -2 ? b == hint[0]
                    : q == -1 ? (b == hint[0] || b == hint[1])
                              : 0) {
                    continue;
                }
                line[0] = (uint8_t)b;
                while (y <= n) { /* je vier Zeilen ein Logarithmus */
                    float product = 1;
                    for (int stop = y + 4 <= n + 1 ? y + 4 : n + 1; y < stop; y++) {
                        const int32_t *row = raw + (size_t)(y - 1) * (size_t)(w + 1);
                        int r = row[1 + i], g = predict(row[0], L[y], up, x ? L[y - 1] : 0),
                            v = ((r < 0 ? 0 : r) + g) & 255;
                        if (r >= 0) {
                            around k = {x ? L[y] : up, up, x ? L[y - 1] : up, P[y], x ? PL[y] : P[y - 1], P[y - 1]};
                            product *= chance(context(model, &k, ch), &k, v);
                        }
                        line[y] = (uint8_t)v;
                        up = v;
                    }
                    c -= log2f_fast(product);
                    if (c >= limit) {
                        break;
                    }
                }
                if (c >= limit) {
                    continue;
                }
                if (after) {
                    around k = {x ? after[i - bpp] : up,
                                up,
                                x ? L[n] : up,
                                ch ? after[i - 1] : 0,
                                ch ? (x ? after[i - 1 - bpp] : P[n]) : 0,
                                P[n]};
                    c += price(model, &k, ch, after[i]);
                    if (c >= limit) {
                        continue;
                    }
                }
                uint64_t mark =
                    digest(line + 1, n); /* gleicher Inhalt der letzten Bildspalte: nur den besten Weg behalten */
                for (int k = 0; k < got && dup < 0; k++) {
                    if (then[next[k].id].mark[ch] == mark) {
                        int equal = 1;
                        for (int j = 0; j < bpp && equal; j++) {
                            equal = j == ch || then[next[k].id].mark[j] == st->mark[j];
                        }
                        if (equal) {
                            dup = k;
                        }
                    }
                }
                int place;
                if (dup >= 0) {
                    if (next[dup].cost <= c) {
                        continue;
                    }
                    at = dup;
                    place = next[dup].id;
                } else if (got < WIDEST) {
                    place = at = got++;
                } else {
                    at = got - 1;
                    place = next[at].id;
                }
                while (at > 0 && next[at - 1].cost > c) {
                    next[at] = next[at - 1];
                    at--;
                }
                next[at].cost = c;
                next[at].id = place;
                then[place] = *st;
                then[place].slot[ch] = (uint16_t)place;
                then[place].mark[ch] = mark;
                memcpy(fresh + (size_t)place * h, line, h);
                bk[place] = (step){(uint16_t)live[s].id, (uint8_t)b};
                limit = got == WIDEST && next[got - 1].cost < next[0].cost + SLACK ? next[got - 1].cost
                                                                                   : next[0].cost + SLACK;
            }
        }
        while (got > 1 && next[got - 1].cost > next[0].cost + SLACK) {
            got--;
        }
        for (int k = 0; k < got; k++) {
            before[(size_t)ch * WIDEST + (size_t)next[k].id] = now[bk[next[k].id].parent].slot[ch];
        }
        float best = next[0].cost;
        total += best;
        for (int k = 0; k < got; k++) {
            live[k].id = next[k].id;
            live[k].cost = next[k].cost - best;
        }
        way *t = now;
        now = then;
        then = t;
        have = got;
    }
    for (int i = w - 1, place = live[0].id; i >= 0; i--) {
        step k = back[(size_t)i * WIDEST + (size_t)place];
        out[i] = k.value;
        place = k.parent;
    }
done:
    free(pool);
    free(line);
    free(before);
    free(now);
    free(then);
    free(back);
    return total;
}

/* Zeilen first..last-1 auf Grundlage von Zeile first-1 berechnen. Unbekannte Rohbytes (raw < 0) tragen in id die Nummer der
 * verlorenen Stelle, von der sie kopiert wurden: Alle Kopien haben denselben Wert, ihre Belege zählen also zusammen.
 * Vorgehen wie beim Kreuzworträtsel: level sagt, wie sicher ein Bildbyte ist (2 exakt, 1 aus Geschätztem berechnet, 0 geraten).
 * Belege zählen nur aus sicherer Umgebung; ist eine Stelle entschieden, werden ihre Kopien sicher und liefern neue Belege.
 * Manche Stellen werden zehntausendfach kopiert, ein Irrtum verdürbe das ganze Bild: Je häufiger die Kopien, desto mehr Belege
 * und desto größerer Abstand sind nötig, jeder Beleg zählt höchstens CAP Bit, und jede Runde prüft alle Entscheidungen neu.
 * Ein Beleg misst, wie viel besser ein Rohwert hierher passt als überall sonst; seine allgemeine Häufigkeit (usual) darf für alle
 * Kopien zusammen nur einmal zählen. Bei seltenen Werten ist der Abzug auf CREDIT Bit begrenzt. Einfarbige Umgebung sagt wenig
 * aus (dort passt fast immer 0) und zählt schwächer.
 * level der Zeile first-1 gibt der Aufrufer vor. far: Modell für den Abstand, wenn die Zeile first-1 in Wahrheit weiter oben liegt
 * (nur für ungefilterte Zeilen, sonst NULL); reach: wie viel diese Zeile noch besagt (1 dicht darüber, 0 weit weg). Rückgabe: Zahl der entschiedenen Stellen. */
#define CAP 10.0f
#define CREDIT 7.0f
#define PER_ROW 6 /* Belege derselben Zeile sind nicht unabhängig */
typedef struct {
    float cost[256], margin;
    int copies, quota, seen, offered, every, row, inrow, rows;
    uint8_t best, sure;
} guess;
typedef struct {
    int y;
    const uint8_t *base;
    const float *model, *far, *credit;
    float reach;
    const int32_t *r, *d;
    const uint8_t *up, *lu;
    int w, bpp, opaque;
    guess *g;
} work;

static inline int least3(int a, int b, int c) {
    int m = a < b ? a : b;
    return m < c ? m : c;
}

/* Nach unbekannten Bytes in Zeilen mit linkem Vorgänger: Wert links von i so bestimmen, dass die Fortsetzung zur Zeile darüber passt.
 * Ein Beweis (*strong) ist das nur, wenn sich auch Farbsprünge decken; in glatten Flächen passt "gleich wie oben" immer ungefähr. */
static int rejoin(const work *k, int f, int i, const uint8_t *o, int *strong) {
    int cand[7], n = 0, best = -1, most = 0, second = 0, edges = 0, bpp = k->bpp;
    for (int j = i, c = 0; j < k->w && c < 4 && k->r[1 + j] >= 0; j += bpp, c++) {
        if (f == 1) {
            int sum = 0;
            for (int q = i; q <= j; q += bpp) {
                sum += k->r[1 + q];
            }
            cand[n++] = (k->up[j] - sum) & 255;
        } else if (c == 0) {
            cand[n++] = k->up[i - bpp];
            cand[n++] = o[i - bpp];
            if (i >= 2 * bpp) {
                cand[n++] = o[i - 2 * bpp];
            }
        }
    }
    if (n < 7) {
        cand[n++] = k->up[i - bpp];
    }
    for (int c = 0; c < n; c++) {
        int left = cand[c], score = 0, judged = 0, sharp = 0;
        for (int j = i; j < k->w && k->r[1 + j] >= 0 && judged < 24; j += bpp) {
            int v = (k->r[1 + j] + predict(f, left, k->up[j], k->up[j - bpp])) & 255;
            if (k->lu[j] && k->lu[j - bpp]) {
                judged++;
                score += v == k->up[j] ? 4 : abs(v - k->up[j]) < 4 ? 1 : -2;
                sharp += v == k->up[j] && abs(v - left) > 3;
            }
            left = v;
        }
        if (judged < 6) {
            continue;
        }
        if (score > most) {
            if (best >= 0 && cand[c] != best) {
                second = most;
            }
            most = score;
            best = cand[c];
            edges = sharp;
        } else if (cand[c] != best && score > second) {
            second = score;
        }
    }
    *strong = edges >= 3 && most >= 20 && most >= second + 8;
    return best;
}

/* Eine Zeile mit Filterart f berechnen; learn: Belege sammeln */
static void compute_row(const work *k, int f, uint8_t *o, uint8_t *lo, int learn) {
    int bpp = k->bpp;
    for (int i = 0; i < k->w; i++) {
        int ch = i % bpp, edge = i < bpp, r = k->r[1 + i];
        if (r >= 0 && !edge && f != 0 && f != 2 && !lo[i - bpp] &&
            k->r[1 + i - bpp] < 0) { /* hinter einer Lücke in der Zeile */
            int strong = 0, left = rejoin(k, f, i, o, &strong);
            if (left >= 0) {
                int id = k->d[1 + i - bpp];
                if (strong && learn && id >= 0 && (i < 2 * bpp || lo[i - 2 * bpp]) &&
                    k->lu[i - bpp]) { /* einzelnes Byte: Wert folgt daraus */
                    int p = predict(f, i < 2 * bpp ? 0 : o[i - 2 * bpp], k->up[i - bpp],
                                    i < 2 * bpp ? 0 : k->up[i - 2 * bpp]);
                    guess *e = k->g + id;
                    if (e->row != k->y) {
                        e->row = k->y;
                        e->inrow = 0;
                        e->rows++;
                    }
                    if (e->seen < e->quota) {
                        e->cost[(left - p) & 255] -= CAP;
                        e->seen++;
                    }
                }
                o[i - bpp] = (uint8_t)left;
                lo[i - bpp] = (uint8_t)strong;
            }
        }
        int b = k->up[i], a = edge ? 0 : o[i - bpp], q = edge ? 0 : k->up[i - bpp], la = edge ? 2 : lo[i - bpp],
            lb = k->lu[i], lq = edge ? 2 : k->lu[i - bpp];
        int p = predict(f, a, b, q), need = f == 0   ? 2
                                            : f == 1 ? la
                                            : f == 2 ? lb
                                            : f == 3 ? (la < lb ? la : lb)
                                                     : least3(la, lb, lq);
        if (r >= 0) {
            o[i] = (uint8_t)(p + r);
            lo[i] = (uint8_t)need;
            continue;
        }
        if (k->opaque && ch == bpp - 1) {
            o[i] = 255;
            lo[i] = 2;
            continue;
        }
        int id = k->d[1 + i];
        if (id < 0) {
            o[i] = (uint8_t)p;
            lo[i] = 0;
            continue;
        }
        guess *g = k->g + id;
        int full = need && lb && (edge || (la && lq)) && (!ch || (lo[i - 1] && k->lu[i - 1]));
        /* Ungefilterte Zeilen: Jeder einzelne Nachbar ist schon ein Beleg. Ränder verlorener Flächen täuschen aber (dort ändert sich
         * die Farbe ja gerade), deshalb wiegt der Vergleich mit der letzten Zeile vor der Lücke (base) viel mehr. */
        int above = !f && !full && !lb && k->far, part = !f && !full && (la || lb || above);
        if (learn && (full || part)) {
            if (g->row != k->y) {
                g->row = k->y;
                g->inrow = 0;
                g->rows++;
            }
            if (g->seen < g->quota && g->inrow < (above ? 40 : PER_ROW) && g->offered++ % (above ? 1 : g->every) == 0) {
                g->inrow++;
                const uint8_t *u = above ? k->base : k->up;
                around n = {edge ? u[i] : a,
                            u[i],
                            edge ? u[i] : u[i - bpp],
                            ch ? o[i - 1] : 0,
                            ch ? (edge ? u[i - 1] : o[i - 1 - bpp]) : 0,
                            ch ? u[i - 1] : 0};
                if (part) { /* fehlende Nachbarn durch die bekannten ersetzen */
                    if (!la || edge) {
                        n.a = n.b;
                    }
                    if (!lb && !above) {
                        n.b = n.a;
                    }
                    if (!la || (!lq && !above)) {
                        n.c = n.b;
                    }
                    if (ch && !(lo[i - 1] && (k->lu[i - 1] || above) && (edge || lo[i - 1 - bpp]))) {
                        n.p = n.pa = n.pb = 0;
                    }
                }
                const float *t = context(above ? k->far : k->model, &n, ch);
                float c[256], low = 1e30f,
                              weight = above  ? k->reach
                                       : part ? 0.1f + 0.4f * (1 - k->reach)
                                              : (la == 2 && lb == 2 && lq == 2 ? 1.0f : 0.6f) *
                                                    (n.a == n.b && n.b == n.c ? 0.3f : 1.0f);
                for (int v = 0; v < 256; v++) {
                    c[v] = chance(t, &n, (p + v) & 255);
                }
                for (int v = 0; v < 256; v++) {
                    c[v] = -log2f_fast(c[v]) - k->credit[v];
                }
                for (int v = 0; v < 256; v++) {
                    if (c[v] < low) {
                        low = c[v];
                    }
                }
                for (int v = 0; v < 256; v++) {
                    g->cost[v] += weight * (c[v] - low > CAP ? CAP : c[v] - low);
                }
                g->seen++;
            }
        }
        if (g->sure) {
            o[i] = (uint8_t)(p + g->best);
            lo[i] = need ? 1 : 0;
        } else {
            o[i] = (uint8_t)(f ? p + g->best : la > lb ? a : b);
            lo[i] = 0;
        } /* ohne Filter ist der Nachbar die beste Vermutung */
    }
}

API int64_t rk_png_fill(const int32_t *raw, const int32_t *id, int64_t ids, int stride, int bpp, int first, int last,
                        uint8_t *image, uint8_t *level, const float *model, const float *far, float reach,
                        const float *usual, const float *usual_kind, int opaque, int passes, uint8_t *value,
                        uint8_t *sure) {
    int w = stride - 1, common = 0;
    int64_t solved = 0;
    float credit[256], expected[256], patience = 1;
    for (int v = 0; v < 256; v++) {
        credit[v] = usual[v] < CREDIT ? usual[v] : CREDIT;
        expected[v] = 3; /* so oft kommt der Wert in diesen Zeilen etwa vor: mehr Kopien sind unglaubwürdig */
        double share = 1;
        for (float u = usual[v]; u > 0; u -= 1) {
            share *= u >= 1 ? 0.5 : 1 - u * 0.5;
        }
        expected[v] += (float)(share * w * (last - first));
    }
    guess *g = malloc(sizeof(guess) * (size_t)(ids + 1));
    uint8_t *trial = malloc((size_t)w), *tl = malloc((size_t)w), *zero = calloc((size_t)w, 1),
            *exact = malloc((size_t)w);
    if (!g || !trial || !tl || !zero || !exact) {
        free(g);
        free(trial);
        free(tl);
        free(zero);
        free(exact);
        return -1;
    }
    memset(exact, 2, (size_t)w);
    for (int v = 1; v < 256; v++) {
        if (usual[v] < usual[common]) {
            common = v;
        }
    }
    for (int64_t i = 0; i < ids; i++) {
        g[i].best = (uint8_t)common;
        g[i].sure = 0;
        g[i].copies = g[i].offered = 0;
        g[i].row = -1;
    }
    for (int64_t i = (int64_t)first * stride; i < (int64_t)last * stride; i++) {
        if (raw[i] < 0 && id[i] >= 0) {
            g[id[i]].copies++;
        }
    }
    for (int64_t i = 0; i < ids; i++) {
        g[i].quota = 24 + g[i].copies / 20 > 600 ? 600 : 24 + g[i].copies / 20;
        g[i].margin = 6 + 2 * log2f_fast(1 + (float)g[i].copies);
    }
    for (int pass = 0; pass < passes; pass++) {
        int final = pass == passes - 1;
        for (int64_t i = 0; i < ids; i++) {
            for (int v = 0; v < 256; v++) {
                g[i].cost[v] =
                    usual[v] + (g[i].copies > expected[v] ? 9 * log2f_fast((float)g[i].copies / expected[v]) : 0);
            }
            g[i].every = g[i].offered > g[i].quota ? g[i].offered * (pass > 1 ? g[i].every : 1) / g[i].quota
                                                   : 1; /* Belege über alle Kopien verteilen */
            if (g[i].every < 1) {
                g[i].every = 1;
            }
            g[i].seen = g[i].offered = g[i].rows = 0;
            g[i].row = -1;
        }
        for (int y = first; y < last; y++) {
            work k = {y,
                      first ? image + (size_t)(first - 1) * w : zero,
                      model,
                      far && first && y < first + 32 ? far : NULL,
                      credit,
                      far ? reach : 0.5f,
                      raw + (size_t)y * stride,
                      id + (size_t)y * stride,
                      y ? image + (size_t)(y - 1) * w : zero,
                      y ? level + (size_t)(y - 1) * w : exact,
                      w,
                      bpp,
                      opaque,
                      g};
            uint8_t *o = image + (size_t)y * w, *lo = level + (size_t)y * w;
            int kind = k.r[0], doubt = 0;
            guess *q = kind < 0 && k.d[0] >= 0 ? g + k.d[0] : NULL;
            if (kind < 0 || kind > 4) { /* Filterart unbekannt: alle fünf vergleichen, wo die Umgebung sicher ist */
                double cost[5], least = 1e300, low = 1e300, next = 1e300;
                int judged[5], common_part = 1 << 30;
                for (int f = 0; f < 5; f++) {
                    float product = 1;
                    double c = 0;
                    int m = 0;
                    compute_row(&k, f, trial, tl, 0);
                    for (int i = bpp; i < w; i++) {
                        if (k.r[1 + i] >= 0 && tl[i] && tl[i - bpp] && k.lu[i] && k.lu[i - bpp] &&
                            !(opaque && i % bpp == bpp - 1)) {
                            int ch = i % bpp;
                            around n = {trial[i - bpp],
                                        k.up[i],
                                        k.up[i - bpp],
                                        ch ? trial[i - 1] : 0,
                                        ch ? trial[i - 1 - bpp] : 0,
                                        ch ? k.up[i - 1] : 0};
                            product *= chance(context(model, &n, ch), &n, trial[i]);
                            m++;
                            if (product < 1e-24f) {
                                c -= log2f_fast(product);
                                product = 1;
                            }
                        }
                    }
                    judged[f] = m;
                    cost[f] = (c - log2f_fast(product)) / (m ? m : 1);
                    if (m >= 60 && m < common_part) {
                        common_part = m;
                    }
                }
                for (int f = 0; f < 5; f++) {
                    if (judged[f] >= 60) {
                        cost[f] *= common_part *
                                   0.5; /* gleiche Zahl von Bildpunkten für alle; benachbarte sind nicht unabhängig */
                        if (cost[f] < least) {
                            least = cost[f];
                        }
                    }
                }
                for (int f = 0; f < 5; f++) { /* nicht beurteilbare Arten lassen sich auch nicht ausschließen */
                    cost[f] = judged[f] >= 60 ? (cost[f] - least > 100 ? 100 : cost[f] - least) : 0;
                    double t = usual_kind[f] + cost[f] +
                               (q ? (q->sure && q->best != f ? 60 : 0) + (q->seen ? q->cost[f] - usual[f] : 0) : 0);
                    if (t < low) {
                        next = low;
                        low = t;
                        kind = f;
                    } else if (t < next) {
                        next = t;
                    }
                }
                doubt = next - low < 12;
                if (q && least < 1e299) {
                    for (int f = 0; f < 5; f++) {
                        q->cost[f] += (float)cost[f];
                    }
                    q->seen++;
                    q->rows++;
                }
            }
            compute_row(&k, kind, o, lo, 1);
            if (doubt) {
                memset(lo, 0, (size_t)w);
            }
        }
        int64_t changed = 0;
        solved = 0;
        for (int64_t i = 0; i < ids; i++) {
            if (g[i].seen) {
                float low = 1e30f, next = 1e30f;
                int best = common;
                for (int v = 0; v < 256; v++) {
                    float c = g[i].cost[v];
                    if (c < low) {
                        next = low;
                        low = c;
                        best = v;
                    } else if (c < next) {
                        next = c;
                    }
                }
                float need = 5 + (g[i].margin - 5) * patience;
                int spread = far                   ? 1
                             : g[i].copies < 100   ? 1
                             : g[i].copies < 1000  ? 4
                             : g[i].copies < 10000 ? 7
                                                   : 10; /* Belege aus so vielen Zeilen */
                int now = g[i].rows >= spread && next - low >= (g[i].sure && best == g[i].best ? need * 0.6f : need);
                if (now != g[i].sure || (now && best != g[i].best)) {
                    changed++;
                }
                g[i].best = (uint8_t)best;
                g[i].sure = (uint8_t)now;
            }
            solved += g[i].sure;
        }
        if (!changed && !final) { /* nichts Neues mehr: Anforderungen senken, dann abschließen */
            if (patience > 0.2f) {
                patience *= 0.7f;
            } else {
                pass = passes - 2;
            }
        }
    }
    for (int64_t i = 0; i < ids; i++) {
        value[i] = g[i].best;
        sure[i] = g[i].sure;
    }
    free(g);
    free(trial);
    free(tl);
    free(zero);
    free(exact);
    return solved;
}

/* Zeile über cur aus deren Rohwerten berechnen (Filter 2 exakt, 3 auf ±1 genau, 4 plausibelste Lösung). */
API void rk_png_row_above(const uint8_t *cur, const int32_t *raw, int filter, int bpp, int w, uint8_t *up) {
    for (int i = 0; i < w; i++) {
        if (raw[i] < 0) {
            up[i] = cur[i];
            continue;
        }
        int p = (cur[i] - raw[i]) & 255, a = i >= bpp ? cur[i - bpp] : 0, c = i >= bpp ? up[i - bpp] : 0;
        if (filter == 2) {
            up[i] = (uint8_t)p;
        } else if (filter == 3) {
            int b = 2 * p - a;
            up[i] = (uint8_t)(b < 0 ? 0 : b > 255 ? 255 : b);
        } else {
            up[i] = (uint8_t)(p == a && i >= bpp && paeth(a, c, c) == a ? c : p);
        }
    }
}

/* ------------------------------------------------------------------ PackBits */

/* Zeilen fester Breite ab pos; liefert die Zahl sauberer Zeilen und deren Endpositionen. */
API int64_t rk_packbits_rows(const uint8_t *b, int64_t pos, int64_t end, int width, int64_t max_rows, int64_t *ends) {
    int64_t r = 0;
    while (r < max_rows && pos < end) {
        int o = 0;
        while (o < width) {
            if (pos >= end) {
                return r;
            }
            int n = b[pos++];
            if (n < 128) {
                o += n + 1;
                pos += n + 1;
            } else if (n > 128) {
                o += 257 - n;
                pos++;
            }
        }
        if (o > width || pos > end) {
            return r;
        }
        while (pos < end && b[pos] == 128) {
            pos++;
        }
        ends[r++] = pos;
    }
    return r;
}
/* Eine Zeile packen; out braucht Platz für n + n / 128 + 1 Bytes. Rückgabe: Länge */
API int rk_packbits_encode(const uint8_t *b, int n, uint8_t *out) {
    int i = 0, o = 0;
    while (i < n) {
        int j = i + 1;
        while (j < n && j - i < 128 && b[j] == b[i]) {
            j++;
        }
        if (j - i >= 3 || (j - i == 2 && j == n)) {
            out[o++] = (uint8_t)(257 - (j - i));
            out[o++] = b[i];
            i = j;
            continue;
        }
        int s = i;
        while (i < n && i - s < 128 && !(i + 2 < n && b[i] == b[i + 1] && b[i] == b[i + 2])) {
            i++;
        }
        out[o++] = (uint8_t)(i - s - 1);
        memcpy(out + o, b + s, (size_t)(i - s));
        o += i - s;
    }
    return o;
}
API void rk_packbits_decode(const uint8_t *b, int64_t n, uint8_t *o, int width) {
    int64_t i = 0;
    int k = 0;
    uint8_t last = 0;
    while (k < width && i < n) {
        int c = b[i++];
        if (c < 128) {
            for (int j = 0; j <= c && k < width; j++) {
                o[k++] = i + j < n ? b[i + j] : 0;
            }
            i += c + 1;
        } else if (c > 128) {
            uint8_t v = i < n ? b[i] : 0;
            i++;
            for (int j = 0; j < 257 - c && k < width; j++) {
                o[k++] = v;
            }
        }
        if (k) {
            last = o[k - 1];
        }
    }
    while (k < width) {
        o[k++] = last;
    }
}

/* ------------------------------------------------------------------ Mustersuche */

/*
 * patterns: n Muster zu 16 Bytes. Treffer (Musternummer, Position) nach hits; höchstens max_hits, je Muster höchstens per_pattern.
 */
API int64_t rk_find_patterns(const uint8_t *data, int64_t bytes, const uint8_t *patterns, int n, int per_pattern,
                             int64_t *hits, int64_t max_hits) {
    enum { HB = 18 };
    int *head = malloc(sizeof(int) << HB), *next = malloc(sizeof(int) * (size_t)(n + 1)),
        *count = calloc((size_t)n + 1, sizeof(int));
    uint8_t *bloom = calloc(1 << 21, 1);
    int64_t found = 0;
    if (!head || !next || !count || !bloom) {
        goto done;
    }
    for (int i = 0; i < 1 << HB; i++) {
        head[i] = -1;
    }
    for (int i = 0; i < n; i++) {
        uint64_t x;
        memcpy(&x, patterns + 16 * (int64_t)i, 8);
        uint32_t h = (uint32_t)((x * 0x9E3779B97F4A7C15ull) >> 40);
        bloom[h >> 3] |= (uint8_t)(1 << (h & 7));
        h &= (1 << HB) - 1;
        next[i] = head[h];
        head[h] = i;
    }
    for (int64_t o = 0; o + 16 <= bytes; o++) {
        uint64_t x;
        memcpy(&x, data + o, 8);
        uint32_t h = (uint32_t)((x * 0x9E3779B97F4A7C15ull) >> 40);
        if (!(bloom[h >> 3] >> (h & 7) & 1)) {
            continue;
        }
        for (int i = head[h & ((1 << HB) - 1)]; i >= 0; i = next[i]) {
            if (count[i] < per_pattern && !memcmp(patterns + 16 * (int64_t)i, data + o, 16)) {
                count[i]++;
                if (found < max_hits) {
                    hits[2 * found] = i;
                    hits[2 * found + 1] = o;
                    found++;
                }
            }
        }
    }
done:
    free(head);
    free(next);
    free(count);
    free(bloom);
    return found;
}
