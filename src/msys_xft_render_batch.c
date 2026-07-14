#define _POSIX_C_SOURCE 200809L

#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <ctype.h>
#include <dlfcn.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

#define REQUEST_MAGIC "MTRQ0001"
#define RESPONSE_MAGIC "MTRS0001"
#define MAGIC_SIZE 8U
#define MAX_REQUESTS 256U
#define MAX_TEXT_BYTES 4096U
#define MAX_TOTAL_TEXT_BYTES (256U * 1024U)
#define MAX_PPM_BYTES (4U * 1024U * 1024U)
#define MAX_BATCH_PPM_BYTES (32U * 1024U * 1024U)
#define MAX_WIDTH 4096U
#define MAX_HEIGHT 512U

typedef struct msys_xft_font {
    int ascent;
    int descent;
    int height;
    int max_advance_width;
    void *charset;
    void *pattern;
} msys_xft_font;

typedef struct msys_xrender_color {
    unsigned short red;
    unsigned short green;
    unsigned short blue;
    unsigned short alpha;
} msys_xrender_color;

typedef struct msys_xft_color {
    unsigned long pixel;
    msys_xrender_color color;
} msys_xft_color;

typedef struct msys_xft_glyph_info {
    unsigned short width;
    unsigned short height;
    short x;
    short y;
    short x_offset;
    short y_offset;
} msys_xft_glyph_info;

typedef void *(*xft_draw_create_fn)(Display *, Drawable, Visual *, Colormap);
typedef void (*xft_draw_destroy_fn)(void *);
typedef msys_xft_font *(*xft_font_open_name_fn)(Display *, int, const char *);
typedef void (*xft_font_close_fn)(Display *, msys_xft_font *);
typedef int (*xft_color_alloc_name_fn)(Display *, Visual *, Colormap,
                                       const char *, msys_xft_color *);
typedef void (*xft_color_free_fn)(Display *, Visual *, Colormap,
                                  msys_xft_color *);
typedef void (*xft_draw_string_utf8_fn)(void *, const msys_xft_color *,
                                        const msys_xft_font *, int, int,
                                        const unsigned char *, int);
typedef void (*xft_text_extents_utf8_fn)(Display *, const msys_xft_font *,
                                         const unsigned char *, int,
                                         msys_xft_glyph_info *);

typedef struct xft_api {
    void *library;
    xft_draw_create_fn draw_create;
    xft_draw_destroy_fn draw_destroy;
    xft_font_open_name_fn font_open_name;
    xft_font_close_fn font_close;
    xft_color_alloc_name_fn color_alloc_name;
    xft_color_free_fn color_free;
    xft_draw_string_utf8_fn draw_string_utf8;
    xft_text_extents_utf8_fn text_extents_utf8;
} xft_api;

typedef struct request {
    uint16_t pixels;
    uint8_t weight;
    uint32_t foreground;
    uint32_t background;
    uint32_t text_length;
    unsigned char *text;
} request;

typedef struct response {
    uint16_t status;
    const char *error;
    uint32_t width;
    uint32_t height;
    int32_t advance;
    uint32_t ppm_length;
    unsigned char *ppm;
} response;

typedef struct cached_font {
    uint16_t pixels;
    uint8_t weight;
    msys_xft_font *font;
} cached_font;

typedef struct renderer {
    Display *display;
    int screen;
    Visual *visual;
    Colormap colormap;
    int depth;
    Window root;
    xft_api api;
    cached_font fonts[192];
    size_t font_count;
} renderer;

static uint16_t read_be16(const unsigned char *data)
{
    return (uint16_t)(((uint16_t)data[0] << 8) | data[1]);
}

static uint32_t read_be32(const unsigned char *data)
{
    return ((uint32_t)data[0] << 24) |
           ((uint32_t)data[1] << 16) |
           ((uint32_t)data[2] << 8) |
           (uint32_t)data[3];
}

static void write_be16(unsigned char *data, uint16_t value)
{
    data[0] = (unsigned char)(value >> 8);
    data[1] = (unsigned char)value;
}

static void write_be32(unsigned char *data, uint32_t value)
{
    data[0] = (unsigned char)(value >> 24);
    data[1] = (unsigned char)(value >> 16);
    data[2] = (unsigned char)(value >> 8);
    data[3] = (unsigned char)value;
}

static int read_exact(FILE *stream, void *buffer, size_t length)
{
    unsigned char *cursor = buffer;
    while (length > 0) {
        size_t amount = fread(cursor, 1, length, stream);
        if (amount == 0)
            return 0;
        cursor += amount;
        length -= amount;
    }
    return 1;
}

static int write_exact(FILE *stream, const void *buffer, size_t length)
{
    return length == 0 || fwrite(buffer, 1, length, stream) == length;
}

static int utf8_is_single_line(const unsigned char *text, size_t length)
{
    size_t offset = 0;
    while (offset < length) {
        uint32_t codepoint;
        unsigned int count;
        unsigned char first = text[offset];
        unsigned int index;

        if (first < 0x80U) {
            codepoint = first;
            count = 1;
        } else if ((first & 0xE0U) == 0xC0U) {
            codepoint = first & 0x1FU;
            count = 2;
            if (codepoint < 2U)
                return 0;
        } else if ((first & 0xF0U) == 0xE0U) {
            codepoint = first & 0x0FU;
            count = 3;
        } else if ((first & 0xF8U) == 0xF0U) {
            codepoint = first & 0x07U;
            count = 4;
            if (codepoint > 4U)
                return 0;
        } else {
            return 0;
        }
        if (count > length - offset)
            return 0;
        for (index = 1; index < count; ++index) {
            if ((text[offset + index] & 0xC0U) != 0x80U)
                return 0;
            codepoint = (codepoint << 6) | (text[offset + index] & 0x3FU);
        }
        if ((count == 2 && codepoint < 0x80U) ||
            (count == 3 && codepoint < 0x800U) ||
            (count == 4 && codepoint < 0x10000U) ||
            codepoint > 0x10FFFFU ||
            (codepoint >= 0xD800U && codepoint <= 0xDFFFU) ||
            codepoint < 0x20U || codepoint == 0x7FU)
            return 0;
        offset += count;
    }
    return length > 0;
}

static void free_requests(request *requests, uint32_t count)
{
    uint32_t index;
    if (requests == NULL)
        return;
    for (index = 0; index < count; ++index)
        free(requests[index].text);
    free(requests);
}

static int read_requests(request **result, uint32_t *result_count)
{
    unsigned char header[12];
    request *requests = NULL;
    uint32_t count;
    uint32_t index;
    size_t total_text = 0;

    *result = NULL;
    *result_count = 0;
    if (!read_exact(stdin, header, sizeof(header)) ||
        memcmp(header, REQUEST_MAGIC, MAGIC_SIZE) != 0) {
        fprintf(stderr, "msys-text-render: invalid request header\n");
        return 0;
    }
    count = read_be32(header + MAGIC_SIZE);
    if (count == 0 || count > MAX_REQUESTS) {
        fprintf(stderr, "msys-text-render: request count out of range\n");
        return 0;
    }
    requests = calloc(count, sizeof(*requests));
    if (requests == NULL)
        return 0;
    for (index = 0; index < count; ++index) {
        unsigned char fixed[16];
        if (!read_exact(stdin, fixed, sizeof(fixed))) {
            fprintf(stderr, "msys-text-render: truncated request frame\n");
            goto failed;
        }
        requests[index].pixels = read_be16(fixed);
        requests[index].weight = fixed[2];
        requests[index].foreground = read_be32(fixed + 4);
        requests[index].background = read_be32(fixed + 8);
        requests[index].text_length = read_be32(fixed + 12);
        if (fixed[3] != 0 || requests[index].pixels < 6 ||
            requests[index].pixels > 96 || requests[index].weight > 1 ||
            requests[index].foreground > 0xFFFFFFU ||
            requests[index].background > 0xFFFFFFU ||
            requests[index].text_length == 0 ||
            requests[index].text_length > MAX_TEXT_BYTES ||
            total_text > MAX_TOTAL_TEXT_BYTES - requests[index].text_length) {
            fprintf(stderr, "msys-text-render: invalid request fields\n");
            goto failed;
        }
        requests[index].text = malloc(requests[index].text_length);
        if (requests[index].text == NULL ||
            !read_exact(stdin, requests[index].text,
                        requests[index].text_length)) {
            fprintf(stderr, "msys-text-render: truncated request text\n");
            goto failed;
        }
        if (!utf8_is_single_line(requests[index].text,
                                 requests[index].text_length)) {
            fprintf(stderr, "msys-text-render: text must be valid single-line UTF-8\n");
            goto failed;
        }
        total_text += requests[index].text_length;
    }
    if (fgetc(stdin) != EOF) {
        fprintf(stderr, "msys-text-render: trailing request bytes\n");
        goto failed;
    }
    *result = requests;
    *result_count = count;
    return 1;

failed:
    free_requests(requests, count);
    return 0;
}

static int load_symbol(void *library, const char *name, void *target,
                       size_t target_size)
{
    void *symbol = dlsym(library, name);
    if (symbol == NULL || target_size != sizeof(symbol))
        return 0;
    memcpy(target, &symbol, sizeof(symbol));
    return 1;
}

static int load_xft(xft_api *api)
{
    memset(api, 0, sizeof(*api));
    api->library = dlopen("libXft.so.2", RTLD_NOW | RTLD_LOCAL);
    if (api->library == NULL)
        return 0;
#define LOAD(field, symbol)                                                    \
    do {                                                                       \
        if (!load_symbol(api->library, symbol, &api->field,                   \
                         sizeof(api->field)))                                  \
            goto failed;                                                       \
    } while (0)
    LOAD(draw_create, "XftDrawCreate");
    LOAD(draw_destroy, "XftDrawDestroy");
    LOAD(font_open_name, "XftFontOpenName");
    LOAD(font_close, "XftFontClose");
    LOAD(color_alloc_name, "XftColorAllocName");
    LOAD(color_free, "XftColorFree");
    LOAD(draw_string_utf8, "XftDrawStringUtf8");
    LOAD(text_extents_utf8, "XftTextExtentsUtf8");
#undef LOAD
    return 1;
failed:
    dlclose(api->library);
    memset(api, 0, sizeof(*api));
    return 0;
}

static int display_name_is_safe(const char *value)
{
    const unsigned char *cursor = (const unsigned char *)value;
    unsigned int digits = 0;
    if (cursor == NULL || *cursor++ != ':')
        return 0;
    while (isdigit(*cursor)) {
        ++digits;
        ++cursor;
    }
    if (digits == 0 || digits > 5)
        return 0;
    if (*cursor == '.') {
        ++cursor;
        digits = 0;
        while (isdigit(*cursor)) {
            ++digits;
            ++cursor;
        }
        if (digits == 0 || digits > 3)
            return 0;
    }
    return *cursor == '\0';
}

static int renderer_open(renderer *value)
{
    const char *display_name = getenv("DISPLAY");
    memset(value, 0, sizeof(*value));
    if (!display_name_is_safe(display_name)) {
        fprintf(stderr, "msys-text-render: DISPLAY must be local :N or :N.S\n");
        return 0;
    }
    if (!load_xft(&value->api)) {
        fprintf(stderr, "msys-text-render: libXft ABI unavailable\n");
        return 0;
    }
    value->display = XOpenDisplay(display_name);
    if (value->display == NULL) {
        fprintf(stderr, "msys-text-render: cannot open DISPLAY\n");
        return 0;
    }
    value->screen = DefaultScreen(value->display);
    value->visual = DefaultVisual(value->display, value->screen);
    value->colormap = DefaultColormap(value->display, value->screen);
    value->depth = DefaultDepth(value->display, value->screen);
    value->root = RootWindow(value->display, value->screen);
    return 1;
}

static void renderer_close(renderer *value)
{
    size_t index;
    for (index = 0; index < value->font_count; ++index) {
        if (value->fonts[index].font != NULL)
            value->api.font_close(value->display, value->fonts[index].font);
    }
    if (value->display != NULL)
        XCloseDisplay(value->display);
    if (value->api.library != NULL)
        dlclose(value->api.library);
    memset(value, 0, sizeof(*value));
}

static msys_xft_font *renderer_font(renderer *value, uint16_t pixels,
                                    uint8_t weight)
{
    size_t index;
    char pattern[192];
    const char *style = weight == 1 ? "Bold" : "Regular";
    msys_xft_font *font;

    for (index = 0; index < value->font_count; ++index) {
        if (value->fonts[index].pixels == pixels &&
            value->fonts[index].weight == weight)
            return value->fonts[index].font;
    }
    if (value->font_count >= sizeof(value->fonts) / sizeof(value->fonts[0]))
        return NULL;
    if (snprintf(pattern, sizeof(pattern),
                 "Noto Sans CJK SC:style=%s:lang=zh-cn:pixelsize=%u:"
                 "antialias=true:hinting=true",
                 style, pixels) >= (int)sizeof(pattern))
        return NULL;
    font = value->api.font_open_name(value->display, value->screen, pattern);
    if (font == NULL) {
        if (snprintf(pattern, sizeof(pattern),
                     "Sans:style=%s:lang=zh-cn:pixelsize=%u:"
                     "antialias=true:hinting=true",
                     style, pixels) >= (int)sizeof(pattern))
            return NULL;
        font = value->api.font_open_name(value->display, value->screen, pattern);
    }
    if (font != NULL) {
        cached_font *entry = &value->fonts[value->font_count++];
        entry->pixels = pixels;
        entry->weight = weight;
        entry->font = font;
    }
    return font;
}

static unsigned char channel(unsigned long pixel, unsigned long mask)
{
    unsigned int shift = 0;
    unsigned long maximum;
    unsigned long component;
    if (mask == 0)
        return 0;
    while ((mask & 1UL) == 0) {
        mask >>= 1;
        ++shift;
    }
    maximum = mask;
    component = (pixel >> shift) & maximum;
    return (unsigned char)((component * 255UL + maximum / 2UL) / maximum);
}

static void rgb_name(char output[8], uint32_t color)
{
    (void)snprintf(output, 8, "#%06X", color);
}

static int render_one(renderer *value, const request *input, response *output)
{
    msys_xft_font *font = renderer_font(value, input->pixels, input->weight);
    msys_xft_glyph_info extents;
    unsigned int width;
    unsigned int height;
    Pixmap pixmap = 0;
    GC gc = NULL;
    XColor background_screen;
    XColor background_exact;
    msys_xft_color foreground_color;
    int color_allocated = 0;
    void *draw = NULL;
    XImage *image = NULL;
    char foreground[8];
    char background[8];
    char ppm_header[64];
    int ppm_header_length;
    size_t pixel_bytes;
    size_t ppm_length;
    size_t cursor;
    unsigned int x;
    unsigned int y;
    int success = 0;

    memset(output, 0, sizeof(*output));
    if (font == NULL) {
        output->status = 1;
        output->error = "font unavailable";
        return 1;
    }
    memset(&extents, 0, sizeof(extents));
    value->api.text_extents_utf8(value->display, font, input->text,
                                 (int)input->text_length, &extents);
    width = (unsigned int)(extents.x_offset > (short)extents.width
                               ? extents.x_offset
                               : extents.width) + 2U;
    height = (unsigned int)(font->ascent + font->descent) + 2U;
    if (width == 0 || height == 0 || width > MAX_WIDTH || height > MAX_HEIGHT) {
        output->status = 2;
        output->error = "result geometry out of range";
        return 1;
    }
    ppm_header_length = snprintf(ppm_header, sizeof(ppm_header),
                                 "P6\n%u %u\n255\n", width, height);
    pixel_bytes = (size_t)width * (size_t)height * 3U;
    ppm_length = (size_t)ppm_header_length + pixel_bytes;
    if (ppm_header_length <= 0 || ppm_length > MAX_PPM_BYTES ||
        ppm_length > UINT32_MAX) {
        output->status = 3;
        output->error = "result image too large";
        return 1;
    }
    output->ppm = malloc(ppm_length);
    if (output->ppm == NULL)
        return 0;
    memcpy(output->ppm, ppm_header, (size_t)ppm_header_length);

    rgb_name(foreground, input->foreground);
    rgb_name(background, input->background);
    pixmap = XCreatePixmap(value->display, value->root, width, height,
                           (unsigned int)value->depth);
    if (pixmap == 0)
        goto done;
    gc = XCreateGC(value->display, pixmap, 0, NULL);
    if (gc == NULL ||
        !XAllocNamedColor(value->display, value->colormap, background,
                          &background_screen, &background_exact))
        goto done;
    XSetForeground(value->display, gc, background_screen.pixel);
    XFillRectangle(value->display, pixmap, gc, 0, 0, width, height);
    draw = value->api.draw_create(value->display, pixmap, value->visual,
                                  value->colormap);
    if (draw == NULL ||
        !value->api.color_alloc_name(value->display, value->visual,
                                     value->colormap, foreground,
                                     &foreground_color))
        goto done;
    color_allocated = 1;
    value->api.draw_string_utf8(draw, &foreground_color, font,
                                1 - extents.x, 1 + font->ascent,
                                input->text, (int)input->text_length);
    XSync(value->display, False);
    image = XGetImage(value->display, pixmap, 0, 0, width, height,
                      AllPlanes, ZPixmap);
    if (image == NULL)
        goto done;
    cursor = (size_t)ppm_header_length;
    for (y = 0; y < height; ++y) {
        for (x = 0; x < width; ++x) {
            unsigned long pixel = XGetPixel(image, (int)x, (int)y);
            output->ppm[cursor++] = channel(pixel, value->visual->red_mask);
            output->ppm[cursor++] = channel(pixel, value->visual->green_mask);
            output->ppm[cursor++] = channel(pixel, value->visual->blue_mask);
        }
    }
    output->width = width;
    output->height = height;
    output->advance = extents.x_offset;
    output->ppm_length = (uint32_t)ppm_length;
    success = 1;

done:
    if (image != NULL)
        XDestroyImage(image);
    if (color_allocated)
        value->api.color_free(value->display, value->visual, value->colormap,
                              &foreground_color);
    if (draw != NULL)
        value->api.draw_destroy(draw);
    if (gc != NULL)
        XFreeGC(value->display, gc);
    if (pixmap != 0)
        XFreePixmap(value->display, pixmap);
    if (!success) {
        free(output->ppm);
        memset(output, 0, sizeof(*output));
        output->status = 4;
        output->error = "X11 render failed";
    }
    return 1;
}

static void free_responses(response *responses, uint32_t count)
{
    uint32_t index;
    if (responses == NULL)
        return;
    for (index = 0; index < count; ++index)
        free(responses[index].ppm);
    free(responses);
}

static int write_responses(const response *responses, uint32_t count)
{
    unsigned char header[12];
    uint32_t index;
    memcpy(header, RESPONSE_MAGIC, MAGIC_SIZE);
    write_be32(header + MAGIC_SIZE, count);
    if (!write_exact(stdout, header, sizeof(header)))
        return 0;
    for (index = 0; index < count; ++index) {
        unsigned char fixed[24];
        size_t error_length = responses[index].error == NULL
                                  ? 0
                                  : strlen(responses[index].error);
        if (error_length > UINT16_MAX)
            return 0;
        write_be16(fixed, responses[index].status);
        write_be16(fixed + 2, (uint16_t)error_length);
        write_be32(fixed + 4, responses[index].width);
        write_be32(fixed + 8, responses[index].height);
        write_be32(fixed + 12, (uint32_t)responses[index].advance);
        write_be32(fixed + 16, responses[index].ppm_length);
        write_be32(fixed + 20, 0);
        if (!write_exact(stdout, fixed, sizeof(fixed)) ||
            !write_exact(stdout, responses[index].error, error_length) ||
            !write_exact(stdout, responses[index].ppm,
                         responses[index].ppm_length))
            return 0;
    }
    return fflush(stdout) == 0;
}

static double monotonic_ms(void)
{
    struct timespec value;
    if (clock_gettime(CLOCK_MONOTONIC, &value) != 0)
        return 0.0;
    return (double)value.tv_sec * 1000.0 + (double)value.tv_nsec / 1000000.0;
}

static void memory_metrics(long *rss, long *pss, long *private_kib)
{
    FILE *stream = fopen("/proc/self/smaps_rollup", "r");
    char line[256];
    long private_clean = 0;
    long private_dirty = 0;
    *rss = 0;
    *pss = 0;
    *private_kib = 0;
    if (stream == NULL)
        return;
    while (fgets(line, sizeof(line), stream) != NULL) {
        (void)sscanf(line, "Rss: %ld kB", rss);
        (void)sscanf(line, "Pss: %ld kB", pss);
        (void)sscanf(line, "Private_Clean: %ld kB", &private_clean);
        (void)sscanf(line, "Private_Dirty: %ld kB", &private_dirty);
    }
    fclose(stream);
    *private_kib = private_clean + private_dirty;
}

int main(int argc, char **argv)
{
    request *requests = NULL;
    response *responses = NULL;
    uint32_t count = 0;
    uint32_t index;
    size_t total_ppm = 0;
    renderer value;
    int renderer_ready = 0;
    int status = 1;
    double started;
    double elapsed;
    struct rusage usage;
    long rss;
    long pss;
    long private_kib;

    if (argc == 2 && strcmp(argv[1], "--describe") == 0) {
        puts("{\"schema\":\"msys.text-render.batch.v1\","
             "\"request_magic\":\"MTRQ0001\","
             "\"response_magic\":\"MTRS0001\","
             "\"max_requests\":256,\"max_text_bytes\":4096}");
        return 0;
    }
    if (argc != 1) {
        fprintf(stderr, "usage: %s [--describe]\n", argv[0]);
        return 2;
    }
    started = monotonic_ms();
    if (!read_requests(&requests, &count))
        return 2;
    responses = calloc(count, sizeof(*responses));
    if (responses == NULL)
        goto done;
    if (!renderer_open(&value))
        goto done;
    renderer_ready = 1;
    for (index = 0; index < count; ++index) {
        if (!render_one(&value, &requests[index], &responses[index]))
            goto done;
        if (responses[index].ppm_length > MAX_BATCH_PPM_BYTES - total_ppm) {
            free(responses[index].ppm);
            memset(&responses[index], 0, sizeof(responses[index]));
            responses[index].status = 5;
            responses[index].error = "batch image limit exceeded";
        } else {
            total_ppm += responses[index].ppm_length;
        }
    }
    if (!write_responses(responses, count))
        goto done;
    status = 0;

done:
    memory_metrics(&rss, &pss, &private_kib);
    elapsed = monotonic_ms() - started;
    if (getrusage(RUSAGE_SELF, &usage) != 0)
        usage.ru_maxrss = 0;
    fprintf(stderr,
            "msys-text-render: requests=%u fonts=%zu elapsed_ms=%.1f "
            "rss_kib=%ld pss_kib=%ld private_kib=%ld peak_rss_kib=%ld\n",
            count, renderer_ready ? value.font_count : 0U, elapsed,
            rss, pss, private_kib, usage.ru_maxrss);
    if (renderer_ready)
        renderer_close(&value);
    free_responses(responses, count);
    free_requests(requests, count);
    return status;
}
