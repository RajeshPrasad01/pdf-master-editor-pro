import os
import sys
import datetime
import re
import io
import hashlib
import pymupdf
from PIL import Image, ImageFilter, ImageEnhance, ImageChops, ImageOps

# Guard against Pillow DecompressionBomb OOM while supporting high-res scanned pages (~200 MP)
Image.MAX_IMAGE_PIXELS = 200_000_000

VALID_IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png')


def log_diagnostic_exception(action_context: str, function_name: str, exc: Exception, log_fn=None):
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    msg = f"[{now_str}] [DIAGNOSTIC_WARN] [FUNC: {function_name}] Task: {action_context} | Error: {type(exc).__name__}: {str(exc)}"
    if log_fn:
        try:
            log_fn(msg)
        except Exception:
            sys.stderr.write(msg + "\n")
    else:
        sys.stderr.write(msg + "\n")


def extract_leading_number(filename):
    match = re.match(r"^(\d+)(?:[\._\-]|\b)", filename)
    if match:
        return int(match.group(1))
    return None


def apply_sharpening(img, factor):
    if factor <= 0:
        return img
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    percent_value = int(factor * 100)
    return img.filter(ImageFilter.UnsharpMask(radius=2, percent=percent_value, threshold=3))


def clean_scan_background(img, factor):
    if factor <= 1.0:
        return img
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    img = ImageEnhance.Brightness(img).enhance(factor)
    img = ImageEnhance.Contrast(img).enhance(factor)
    return img


def convert_to_monochrome_safe(img, bg_factor=1.0):
    if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in getattr(img, 'info', {})):
        bg = Image.new('RGB', img.size, (255, 255, 255))
        rgba = img.convert('RGBA')
        bg.paste(rgba, mask=rgba.split()[3])
        img = bg
    elif img.mode != 'RGB':
        img = img.convert('RGB')

    r, g, b = img.split()
    darkest = ImageChops.darker(ImageChops.darker(r, g), b)

    if bg_factor > 1.0:
        enh = ImageEnhance.Contrast(darkest).enhance(min(1.3, bg_factor))
        threshold = int(min(215, 190 * (1.0 + (bg_factor - 1.0) * 0.4)))
    else:
        enh = darkest
        threshold = 195

    table = [0 if i < threshold else 255 for i in range(256)]
    return enh.point(table, '1')


def _is_flat_graphic(pil_im):
    """
    Fast content-type detector (Adobe-style): distinguishes flat UI screenshots,
    charts, and line-art graphics (which compress sharper & smaller as indexed PNG)
    from natural continuous-tone photographs (which belong in progressive 4:2:0 JPEG).
    """
    try:
        thumb = pil_im.convert('RGB')
        if thumb.width > 128 or thumb.height > 128:
            thumb.thumbnail((128, 128), Image.Resampling.NEAREST)
        colors = thumb.getcolors(maxcolors=96)
        return colors is not None and len(colors) <= 64
    except Exception:
        return False


def _save_pdf_optimized(doc, is_orig_enc=False, password=None, orig_perms=0, subset_fonts=True, fast_mode=False):
    """
    Saves PDF with Adobe-style structural optimization:
    - Font subsetting (strips unused glyphs from full embedded TrueType/CID fonts)
    - PDF 1.5 compressed object streams (use_objstms=True)
    - Garbage collection & stream deflation (skips slow content-stream `clean=True` which
      re-tokenizes every vector path and can burn 30s+ on 150+ page Chromium PDFs)
    - Preserves original AES-256 encryption & permissions when present
    """
    if subset_fonts:
        try:
            doc.subset_fonts()
        except Exception:
            pass

    save_kwargs = dict(
        garbage=3 if fast_mode else 3,
        deflate=True,
        deflate_fonts=True,
    )
    try:
        import inspect
        sig = inspect.signature(doc.tobytes)
        if 'use_objstms' in sig.parameters:
            save_kwargs['use_objstms'] = True
    except Exception:
        pass

    if is_orig_enc and password:
        save_kwargs.update(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw=password,
            owner_pw=password,
            permissions=orig_perms
        )
    return doc.tobytes(**save_kwargs)


def _compute_xref_effective_dpi_map(doc):
    """
    Computes each unique image XRef's rendered DPI quickly (resolves each unique XRef on
    its first pages rather than re-parsing 170+ identical header-logo pages!).
    """
    eff_dpi_map = {}
    page_count = len(doc)
    # On large PDFs (> 40 pages), resolve each unique XRef once instead of scanning 170x repeated logos
    stop_after_first = (page_count > 40)
    for page in doc:
        try:
            imgs = page.get_images(full=True)
            if not imgs:
                continue
            for img_info in imgs:
                xref = img_info[0]
                if stop_after_first and xref in eff_dpi_map:
                    continue
                px_w = img_info[2] or 0
                px_h = img_info[3] or 0
                if px_w <= 2 or px_h <= 2:
                    continue
                rects = page.get_image_rects(xref)
                if not rects:
                    continue
                for r in rects:
                    w_in = max(0.05, r.width / 72.0)
                    h_in = max(0.05, r.height / 72.0)
                    dpi_val = max(px_w / w_in, px_h / h_in)
                    if xref not in eff_dpi_map or dpi_val > eff_dpi_map[xref]:
                        eff_dpi_map[xref] = dpi_val
        except Exception:
            pass
    return eff_dpi_map


def _encode_single_image(pil_im, orig_raw_len, orig_w, orig_h, eff_dpi, target_dpi, scale_ratio,
                         jpeg_q, c_mode, sharpen, bg_clean, has_alpha, flatten_alpha=False,
                         prefer_smaller=True):
    """
    Encodes a single PIL image using Adobe-style smart rules:
    - Effective DPI downsampling (never blurs images already at or below target DPI)
    - Progressive 4:2:0 JPEG for photographs
    - Indexed/optimized PNG for flat graphics/screenshots (picks smaller of PNG vs JPEG)
    - Safe alpha handling (or white-flattened JPEG in extreme target-size emergencies)
    """
    # Compute smart resize factor: combine effective-DPI cap with manual scale_ratio
    resize_factor = 1.0
    if target_dpi and eff_dpi and eff_dpi > (target_dpi * 1.05):
        resize_factor = min(resize_factor, target_dpi / eff_dpi)
    if scale_ratio and scale_ratio < 0.98:
        # Respect explicit manual scale down even if effective DPI metadata is unavailable
        resize_factor = min(resize_factor, scale_ratio)

    if resize_factor < 0.96:
        new_w = max(8, int(round(orig_w * resize_factor)))
        new_h = max(8, int(round(orig_h * resize_factor)))
        if new_w < orig_w or new_h < orig_h:
            resamp = Image.Resampling.BILINEAR if (orig_w * orig_h > 1_200_000) else Image.Resampling.LANCZOS
            pil_im = pil_im.resize((new_w, new_h), resamp)

    # Optionally flatten alpha onto white in extreme target-size emergencies
    if has_alpha and flatten_alpha:
        bg = Image.new('RGB', pil_im.size, (255, 255, 255))
        rgba = pil_im.convert('RGBA')
        bg.paste(rgba, mask=rgba.split()[3])
        pil_im = bg
        has_alpha = False

    # Optional visual enhancements (preserving alpha band)
    if sharpen > 0.0 or bg_clean > 1.0:
        alpha_band = None
        if has_alpha and pil_im.mode in ('RGBA', 'LA'):
            rgba_tmp = pil_im.convert('RGBA')
            alpha_band = rgba_tmp.split()[3]
            pil_im = rgba_tmp.convert('RGB')
        if sharpen > 0.0:
            pil_im = apply_sharpening(pil_im, sharpen)
        if bg_clean > 1.0:
            pil_im = clean_scan_background(pil_im, bg_clean)
        if alpha_band is not None:
            pil_im = pil_im.convert('RGBA')
            pil_im.putalpha(alpha_band)

    out_b = io.BytesIO()

    if c_mode == 'grayscale':
        if has_alpha:
            rgba = pil_im.convert('RGBA')
            _, _, _, a = rgba.split()
            gray = ImageOps.grayscale(rgba.convert('RGB'))
            out_im = Image.merge('RGBA', (gray, gray, gray, a))
            out_im.save(out_b, format='PNG', optimize=True)
        else:
            out_im = pil_im.convert('L')
            try:
                out_im.save(out_b, format='JPEG', quality=jpeg_q, optimize=True, progressive=True)
            except Exception:
                out_b = io.BytesIO()
                out_im.save(out_b, format='JPEG', quality=jpeg_q, optimize=True)

    elif c_mode == 'monochrome':
        if has_alpha:
            rgba = pil_im.convert('RGBA')
            _, _, _, a = rgba.split()
            gray = ImageOps.autocontrast(rgba.convert('L'))
            out_im = Image.merge('RGBA', (gray, gray, gray, a))
            out_im.save(out_b, format='PNG', optimize=True)
        else:
            gray = pil_im.convert('L')
            hist = gray.histogram()
            tot = sum(hist)
            mean_val = sum(i * n for i, n in enumerate(hist)) / tot if tot else 128
            variance = sum(((i - mean_val) ** 2) * n for i, n in enumerate(hist)) / tot if tot else 0
            is_photo_or_dark = (mean_val < 155) or (variance > 1200)
            if is_photo_or_dark:
                enhanced = ImageOps.autocontrast(gray, cutoff=2)
                out_im = enhanced.convert('1', dither=Image.Dither.FLOYDSTEINBERG)
                out_im.save(out_b, format='PNG', optimize=True)
            else:
                mono_im = convert_to_monochrome_safe(pil_im, bg_factor=bg_clean)
                mono_im.save(out_b, format='PNG', optimize=True)

    else:
        # Smart Full-Color mode
        if has_alpha:
            safe_im = pil_im.convert('RGBA') if pil_im.mode not in ('RGBA', 'LA', 'P') else pil_im
            safe_im.save(out_b, format='PNG', optimize=True)
        else:
            rgb_im = pil_im.convert('RGB')
            # Progressive JPEG with 4:2:0 chroma subsampling (Adobe photo standard)
            jpg_buf = io.BytesIO()
            try:
                rgb_im.save(jpg_buf, format='JPEG', quality=jpeg_q, optimize=True, progressive=True, subsampling=2)
            except Exception:
                jpg_buf = io.BytesIO()
                rgb_im.save(jpg_buf, format='JPEG', quality=jpeg_q, optimize=True)
            best_bytes = jpg_buf.getvalue()

            # For flat graphics/screenshots/charts, compare adaptive indexed PNG vs JPEG and pick smaller
            if jpeg_q >= 25 and (rgb_im.width * rgb_im.height <= 2_500_000) and _is_flat_graphic(rgb_im):
                try:
                    png_buf = io.BytesIO()
                    pal_im = rgb_im.convert('P', palette=Image.Palette.ADAPTIVE, colors=64)
                    pal_im.save(png_buf, format='PNG', compress_level=4, optimize=False)
                    png_bytes = png_buf.getvalue()
                    if len(png_bytes) < len(best_bytes):
                        best_bytes = png_bytes
                except Exception:
                    pass
            out_b = io.BytesIO(best_bytes)

    encoded = out_b.getvalue()
    # Never-bloat per-image guard when no deliberate color/sharpen/bg visual transform was requested
    if prefer_smaller and c_mode == 'color' and sharpen <= 0.0 and bg_clean <= 1.0 and orig_raw_len > 0:
        if len(encoded) >= orig_raw_len:
            return None
    return encoded


def probe_pdf_components(pdf_bytes, password=None):
    """
    Rapidly probes the PDF structure using PyMuPDF and computes BOTH exact component
    breakdown AND real calibrated size anchors for this specific PDF (lossless floor,
    sample-calibrated image compression ratios, and minimum safe floor), enabling
    highly accurate Live Estimated Size predictions in both Manual and Target Size modes.
    """
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    try:
        is_enc = bool(doc.is_encrypted)
        orig_perms = doc.permissions
        if is_enc and password:
            doc.authenticate(password)

        total_bytes = len(pdf_bytes)
        image_bytes = 0
        font_bytes = 0
        content_bytes = 0
        image_count = 0
        seen_xrefs = set()
        seen_font_stream_xrefs = set()
        largest_images = []  # (raw_len, xref, smask_xref)

        def _extract_ref_xref(xref_obj_str, key_name):
            m = re.search(rf"/{key_name}\s+(\d+)\s+0\s+R", xref_obj_str or "")
            return int(m.group(1)) if m else 0

        eff_dpi_map = _compute_xref_effective_dpi_map(doc)

        for xref in range(1, doc.xref_length()):
            try:
                if doc.xref_is_image(xref):
                    raw_s = doc.xref_stream_raw(xref) if hasattr(doc, "xref_stream_raw") else None
                    if raw_s is None:
                        ext = doc.extract_image(xref)
                        raw_s = ext.get("image") if ext else None
                    sz = len(raw_s) if raw_s else 0
                    image_bytes += sz
                    image_count += 1
                    seen_xrefs.add(xref)
                    if sz > 1024:
                        largest_images.append((sz, xref))
                elif doc.xref_is_font(xref):
                    seen_xrefs.add(xref)
                    obj_str = doc.xref_object(xref, compressed=False)
                    desc_xrefs = []
                    fd = _extract_ref_xref(obj_str, "FontDescriptor")
                    if fd:
                        desc_xrefs.append(fd)
                    m_df = re.search(r"/DescendantFonts\s*\[\s*(\d+)\s+0\s+R", obj_str or "")
                    if m_df:
                        cid_xref = int(m_df.group(1))
                        cid_str = doc.xref_object(cid_xref, compressed=False)
                        fd2 = _extract_ref_xref(cid_str, "FontDescriptor")
                        if fd2:
                            desc_xrefs.append(fd2)
                    for dx in desc_xrefs:
                        fd_str = doc.xref_object(dx, compressed=False)
                        for ff_key in ("FontFile", "FontFile2", "FontFile3"):
                            ff_xref = _extract_ref_xref(fd_str, ff_key)
                            if ff_xref and ff_xref not in seen_font_stream_xrefs:
                                seen_font_stream_xrefs.add(ff_xref)
                                seen_xrefs.add(ff_xref)
                                raw_f = doc.xref_stream_raw(ff_xref) if hasattr(doc, "xref_stream_raw") else None
                                font_bytes += len(raw_f) if raw_f else 0
            except Exception as e:
                log_diagnostic_exception(f"Probing xref {xref} for image/font streams", "probe_pdf_components", e)

        for page in doc:
            try:
                for cx in page.get_contents():
                    if cx not in seen_xrefs:
                        raw_s = doc.xref_stream_raw(cx) if hasattr(doc, "xref_stream_raw") else None
                        content_bytes += len(raw_s) if raw_s else 0
                        seen_xrefs.add(cx)
            except Exception as e:
                log_diagnostic_exception("Probing page contents stream", "probe_pdf_components", e)

        # Fast non-blocking text detection (check first 5 pages instead of extracting text on all 171 pages!)
        has_native_text = any(len(doc[pi].get_text().strip()) > 0 for pi in range(min(5, len(doc))))
        page_count = len(doc)
        image_bytes = min(total_bytes, image_bytes)
        font_bytes = min(total_bytes, font_bytes)
        content_bytes = min(total_bytes, content_bytes)
        other_bytes = max(0, total_bytes - (image_bytes + font_bytes + content_bytes))

        # Fast structural lossless floor estimate:
        # Only run live lossless rebuild on small PDFs (<= 25 pages & <= 4 MB); on huge PDFs estimate cleanly
        # in 1ms so /api/compress-probe NEVER blocks or triggers Nginx 504 Gateway Time-out!
        lossless_bytes = total_bytes
        if page_count <= 25 and total_bytes <= 4 * 1024 * 1024:
            try:
                d_lossless = pymupdf.open(stream=pdf_bytes, filetype="pdf")
                try:
                    if d_lossless.is_encrypted and password:
                        d_lossless.authenticate(password)
                    ll_out = _save_pdf_optimized(d_lossless, is_orig_enc=is_enc, password=password, orig_perms=orig_perms, subset_fonts=True, fast_mode=True)
                    lossless_bytes = min(total_bytes, len(ll_out))
                finally:
                    d_lossless.close()
            except Exception:
                lossless_bytes = total_bytes
        else:
            est_font_save = int(font_bytes * 0.35) if font_bytes > 64 * 1024 else 0
            est_obj_save = int(other_bytes * 0.15)
            lossless_bytes = max(2048, total_bytes - est_font_save - est_obj_save)

        # Non-image floor after font subsetting & object stream compression
        non_image_floor_bytes = max(2048, lossless_bytes - image_bytes)

        # Sample up to 2 largest images (3 on small docs) to measure empirical compression ratios fast!
        sample_ratios = {
            "color_q70": 0.72,
            "color_q40": 0.45,
            "color_q20": 0.28,
            "color_q10_s50": 0.11,
            "gray_q40": 0.34,
            "gray_q15_s50": 0.08,
            "mono_s100": 0.16,
            "mono_s50": 0.06,
        }
        if largest_images:
            largest_images.sort(reverse=True)
            samples = largest_images[:(2 if page_count > 30 else 3)]
            sample_orig_sum = 0
            acc = {k: 0 for k in sample_ratios}
            for sz, sxref in samples:
                try:
                    ext = doc.extract_image(sxref)
                    if not ext or not ext.get('image'):
                        continue
                    raw_im_bytes = ext['image']
                    pil_im = Image.open(io.BytesIO(raw_im_bytes))
                    ow, oh = pil_im.width, pil_im.height
                    edpi = eff_dpi_map.get(sxref, 150.0)
                    sample_orig_sum += sz
                    has_a = pil_im.mode in ('RGBA', 'LA') or (pil_im.mode == 'P' and 'transparency' in pil_im.info)

                    configs = [
                        ("color_q70", 150, 1.0, 70, 'color', False),
                        ("color_q40", 150, 1.0, 40, 'color', False),
                        ("color_q20", 130, 1.0, 20, 'color', False),
                        ("color_q10_s50", 72, 0.50, 10, 'color', True),
                        ("gray_q40", 150, 1.0, 40, 'grayscale', False),
                        ("gray_q15_s50", 72, 0.50, 15, 'grayscale', True),
                        ("mono_s100", 150, 1.0, 25, 'monochrome', True),
                        ("mono_s50", 72, 0.50, 25, 'monochrome', True),
                    ]
                    for key, tdpi, sc, q, cm, fl_a in configs:
                        enc = _encode_single_image(
                            pil_im.copy(), sz, ow, oh, edpi, tdpi, sc, q, cm,
                            sharpen=0.0, bg_clean=1.0, has_alpha=has_a,
                            flatten_alpha=fl_a, prefer_smaller=(cm == 'color' and not fl_a)
                        )
                        acc[key] += len(enc) if enc is not None else sz
                except Exception:
                    pass
            if sample_orig_sum > 0:
                for k in sample_ratios:
                    sample_ratios[k] = round(max(0.02, min(1.05, acc[k] / sample_orig_sum)), 4)

        min_achievable_bytes = int(non_image_floor_bytes + image_bytes * min(sample_ratios["color_q10_s50"], sample_ratios["gray_q15_s50"], sample_ratios["mono_s50"]) * 0.75)
        min_achievable_bytes = min(lossless_bytes, max(2048, min_achievable_bytes))
    finally:
        doc.close()

    return {
        "total_bytes": total_bytes,
        "total_kb": round(total_bytes / 1024.0, 1),
        "lossless_bytes": lossless_bytes,
        "lossless_kb": round(lossless_bytes / 1024.0, 1),
        "non_image_floor_bytes": non_image_floor_bytes,
        "non_image_floor_kb": round(non_image_floor_bytes / 1024.0, 1),
        "min_achievable_bytes": min_achievable_bytes,
        "min_achievable_kb": round(min_achievable_bytes / 1024.0, 1),
        "image_bytes": image_bytes,
        "image_kb": round(image_bytes / 1024.0, 1),
        "font_bytes": font_bytes,
        "font_kb": round(font_bytes / 1024.0, 1),
        "content_bytes": content_bytes,
        "content_kb": round(content_bytes / 1024.0, 1),
        "other_bytes": other_bytes,
        "other_kb": round(other_bytes / 1024.0, 1),
        "image_count": image_count,
        "page_count": page_count,
        "has_native_text": has_native_text,
        "sample_ratios": sample_ratios
    }


def _run_single_compression_pass(input_bytes, quality=35, dpi=150, c_mode='color', sharpen=0.0,
                                 bg_clean=1.0, scale=1.0, password=None, log_fn=None,
                                 flatten_alpha=False, scrub_metadata=False, subset_fonts=True,
                                 eff_dpi_map=None, image_extract_cache=None):
    """
    Executes a single Adobe-style optimization pass using PyMuPDF + Pillow:
    1. Effective rendered-DPI downsampling (reuses precomputed eff_dpi_map & extracted image cache!)
    2. Progressive 4:2:0 JPEG for photos, adaptive indexed PNG for flat screenshots/charts
    3. Per-image never-bloat guard (skips re-encoding if original stream is already smaller)
    4. Font subsetting + PDF 1.5 object streams + fast stream deflation
    5. Safe alpha/SMask & CMYK handling + AES-256 encryption preservation
    """
    doc = pymupdf.open(stream=input_bytes, filetype="pdf")
    try:
        is_orig_enc = bool(doc.is_encrypted)
        orig_perms = doc.permissions
        if is_orig_enc and password:
            doc.authenticate(password)

        if eff_dpi_map is None:
            eff_dpi_map = _compute_xref_effective_dpi_map(doc)
        processed_xrefs = set()
        encoded_hash_cache = {}

        scale_ratio = min(1.0, max(0.10, float(scale or 1.0)))
        target_dpi = int(dpi) if dpi else int(round(200 * scale_ratio))
        jpeg_q = max(5, min(95, int(quality or 25)))

        for page in doc:
            for img_info in page.get_images(full=True):
                xref = img_info[0]
                smask_xref = img_info[1] if len(img_info) > 1 else 0
                if xref in processed_xrefs:
                    continue
                processed_xrefs.add(xref)

                try:
                    # Reuse cached raw image + smask bytes across multi-tier target passes (zero duplicate extract_image!)
                    if image_extract_cache is not None and xref in image_extract_cache:
                        cached_entry = image_extract_cache[xref]
                    else:
                        ext_data = doc.extract_image(xref)
                        if not ext_data or not ext_data.get('image'):
                            cached_entry = None
                        else:
                            sm_bytes = None
                            if smask_xref > 0:
                                try:
                                    sm_data = doc.extract_image(smask_xref)
                                    if sm_data and sm_data.get('image'):
                                        sm_bytes = sm_data['image']
                                except Exception as e_sm:
                                    log_diagnostic_exception(f"Loading SMask {smask_xref} for xref {xref}", "_run_single_compression_pass", e_sm, log_fn=log_fn)
                            cached_entry = (ext_data['image'], sm_bytes)
                        if image_extract_cache is not None:
                            image_extract_cache[xref] = cached_entry

                    if not cached_entry:
                        continue

                    raw_bytes, sm_bytes = cached_entry
                    raw_len = len(raw_bytes)
                    # Skip tiny <= 2KB icons/logos unless color/monochrome transform was requested
                    if raw_len <= 2048 and c_mode == 'color' and sharpen <= 0.0 and bg_clean <= 1.0:
                        continue

                    pil_im = Image.open(io.BytesIO(raw_bytes))
                    orig_w, orig_h = pil_im.width, pil_im.height
                    if orig_w <= 2 and orig_h <= 2:
                        continue

                    smask_merged = False
                    if sm_bytes:
                        try:
                            sm_im = Image.open(io.BytesIO(sm_bytes)).convert('L')
                            if sm_im.size != pil_im.size:
                                sm_im = sm_im.resize(pil_im.size, Image.Resampling.BILINEAR)
                            rgba_im = pil_im.convert('RGBA')
                            rgba_im.putalpha(sm_im)
                            pil_im = rgba_im
                            smask_merged = True
                        except Exception as e_sm:
                            log_diagnostic_exception(f"Merging SMask {smask_xref} for xref {xref}", "_run_single_compression_pass", e_sm, log_fn=log_fn)

                    has_alpha = (
                        smask_merged
                        or pil_im.mode in ('RGBA', 'LA')
                        or (pil_im.mode == 'P' and 'transparency' in pil_im.info)
                        or (smask_xref > 0)
                    )

                    eff_dpi = eff_dpi_map.get(xref, 200.0)
                    encoded_bytes = _encode_single_image(
                        pil_im, raw_len, orig_w, orig_h, eff_dpi, target_dpi, scale_ratio,
                        jpeg_q, c_mode, sharpen, bg_clean, has_alpha,
                        flatten_alpha=flatten_alpha, prefer_smaller=True
                    )
                    if encoded_bytes is None:
                        continue

                    h_key = hashlib.sha256(encoded_bytes).hexdigest()
                    if h_key not in encoded_hash_cache:
                        encoded_hash_cache[h_key] = encoded_bytes
                    page.replace_image(xref, stream=encoded_hash_cache[h_key])

                    if smask_xref > 0 and not smask_merged and not flatten_alpha and scale_ratio >= 0.95:
                        try:
                            doc.xref_set_key(xref, 'SMask', f'{smask_xref} 0 R')
                        except Exception as e_rsm:
                            log_diagnostic_exception(f"Restoring SMask {smask_xref} on xref {xref}", "_run_single_compression_pass", e_rsm, log_fn=log_fn)

                except Exception as e:
                    log_diagnostic_exception(f"Processing image stream for xref {xref}", "_run_single_compression_pass", e, log_fn=log_fn)

        if scrub_metadata:
            try:
                # Never pass clean_pages=True here — it re-parses every vector stream and causes 504 timeouts on large PDFs!
                doc.scrub(attached_files=True, clean_pages=False, embedded_files=False, xml_metadata=True)
            except Exception as e_sc:
                log_diagnostic_exception("Scrubbing PDF metadata", "_run_single_compression_pass", e_sc, log_fn=log_fn)

        compressed_bytes = _save_pdf_optimized(
            doc, is_orig_enc=is_orig_enc, password=password, orig_perms=orig_perms, subset_fonts=subset_fonts, fast_mode=True
        )
    finally:
        doc.close()
    return compressed_bytes


def compress_pdf_bytes(input_bytes, quality_level=25, sharpen_factor=0.0, bg_factor=1.0,
                       target_size_bytes=None, color_mode='color', scale_factor=1.0,
                       is_extreme=False, log_fn=None, password=None, subset_fonts=True):
    """
    Smart Adobe-inspired PDF Compression Engine supporting two clean mutually-exclusive modes
    with precomputed DPI/image caching, smart target-ratio tier jumping, and a hard wall-clock
    time budget so large multi-hundred-page PDFs NEVER trigger HTTP 504 Gateway Time-outs.
    """
    import time as _time
    start_ts = _time.monotonic()
    # Hard safety deadline well below Nginx proxy_read_timeout so users ALWAYS receive a valid result
    max_search_seconds = 45.0

    def _log(msg):
        if log_fn:
            log_fn(msg)
        else:
            print(f"[COMPRESS] {msg}", flush=True)

    orig_size_kb = len(input_bytes) / 1024.0
    has_target = target_size_bytes is not None and float(target_size_bytes) > 0
    target_limit = float(target_size_bytes) if has_target else None
    is_extreme = bool(is_extreme)
    is_group2 = has_target or is_extreme

    # Precompute effective DPI map & lightweight stats ONCE (shared across all passes — zero duplicate probe!)
    shared_eff_dpi_map = {}
    shared_img_cache = {}
    img_count_fast = 0
    page_count_fast = 0
    try:
        _d_meta = pymupdf.open(stream=input_bytes, filetype="pdf")
        try:
            if _d_meta.is_encrypted and password:
                _d_meta.authenticate(password)
            page_count_fast = len(_d_meta)
            shared_eff_dpi_map = _compute_xref_effective_dpi_map(_d_meta)
            img_count_fast = len(shared_eff_dpi_map)
        finally:
            _d_meta.close()
    except Exception:
        pass

    _log("=================== SMART PDF COMPRESSION PIPELINE ===================")
    _log(f"Input Document Size      : {orig_size_kb:.2f} KB ({len(input_bytes):,} bytes) | {page_count_fast} page(s), {img_count_fast} unique image(s)")

    # ------------------------------------------------------------------
    # MODE A: Manual Optimization (Group 1)
    # ------------------------------------------------------------------
    if not is_group2:
        c_mode = (color_mode or 'color').lower()
        if c_mode not in ('color', 'grayscale', 'monochrome'):
            c_mode = 'color'
        quality_level = max(5, min(95, int(quality_level or 25)))
        scale_factor = max(0.20, min(1.0, float(scale_factor or 1.0)))
        sharpen_factor = max(0.0, min(2.0, float(sharpen_factor or 0.0)))
        bg_factor = max(1.0, min(2.0, float(bg_factor or 1.0)))
        dpi_target = int(round(200 * scale_factor))

        _log(f"Active Mode              : GROUP 1 (Manual Optimization)")
        _log(f"Parameters               : Q={quality_level}%, Mode={c_mode.upper()}, Scale={scale_factor*100:.0f}% ({dpi_target} DPI), BG={bg_factor:.2f}x, Sharpen={sharpen_factor:.2f}x")

        compressed_data = _run_single_compression_pass(
            input_bytes,
            quality=quality_level,
            dpi=dpi_target,
            c_mode=c_mode,
            sharpen=sharpen_factor,
            bg_clean=bg_factor,
            scale=scale_factor,
            password=password,
            log_fn=_log,
            flatten_alpha=False,
            scrub_metadata=False,
            subset_fonts=bool(subset_fonts),
            eff_dpi_map=shared_eff_dpi_map,
            image_extract_cache=shared_img_cache
        )

        if c_mode == 'color' and sharpen_factor == 0.0 and bg_factor <= 1.0 and len(compressed_data) > len(input_bytes):
            _log("Note: Output exceeded original size; retaining original compact PDF.")
            compressed_data = input_bytes

        new_size_kb = len(compressed_data) / 1024.0
        reduction = round(((orig_size_kb - new_size_kb) / orig_size_kb) * 100.0, 2) if orig_size_kb > 0 else 0.0
        _log(f"Final Manual Result      : {orig_size_kb:.2f} KB -> {new_size_kb:.2f} KB ({-reduction:+.1f}%) in {_time.monotonic()-start_ts:.1f}s")
        return compressed_data, orig_size_kb, new_size_kb, reduction, True

    # ------------------------------------------------------------------
    # MODE B: Group 2 — Target Maximum File Size Limit / Extreme Mode
    # ------------------------------------------------------------------
    _log(f"Active Mode              : GROUP 2 ({'Target Limit: ' + str(round(target_limit/1024.0, 1)) + ' KB' if has_target else 'Extreme Auto-Optimization'}) | Group 1 overrides IGNORED")

    if is_extreme and not has_target:
        compressed_data = _run_single_compression_pass(
            input_bytes,
            quality=12,
            dpi=72,
            c_mode='color',
            sharpen=0.0,
            bg_clean=1.0,
            scale=0.50,
            password=password,
            log_fn=_log,
            flatten_alpha=True,
            scrub_metadata=True,
            subset_fonts=bool(subset_fonts),
            eff_dpi_map=shared_eff_dpi_map,
            image_extract_cache=shared_img_cache
        )
        if len(compressed_data) > len(input_bytes):
            compressed_data = input_bytes
        new_size_kb = len(compressed_data) / 1024.0
        reduction = round(((orig_size_kb - new_size_kb) / orig_size_kb) * 100.0, 2) if orig_size_kb > 0 else 0.0
        _log(f"Final Extreme Result     : {orig_size_kb:.2f} KB -> {new_size_kb:.2f} KB ({-reduction:+.1f}%) in {_time.monotonic()-start_ts:.1f}s")
        return compressed_data, orig_size_kb, new_size_kb, reduction, True

    best_under_target = None
    smallest_overall = input_bytes
    final_desc = "Original"

    def _try_candidate(label, quality, dpi, c_mode, scale, flatten_alpha=False, scrub=True):
        nonlocal best_under_target, smallest_overall, final_desc
        cand = _run_single_compression_pass(
            input_bytes,
            quality=quality,
            dpi=dpi,
            c_mode=c_mode,
            sharpen=0.0,
            bg_clean=1.0,
            scale=scale,
            password=password,
            log_fn=_log,
            flatten_alpha=flatten_alpha,
            scrub_metadata=scrub,
            subset_fonts=bool(subset_fonts),
            eff_dpi_map=shared_eff_dpi_map,
            image_extract_cache=shared_img_cache
        )
        kb = len(cand) / 1024.0
        _log(f"  [{label}] Mode={c_mode.upper()}, DPI={dpi}, Q={quality}% -> {kb:.2f} KB (Limit: {target_limit/1024.0:.1f} KB)")
        if len(cand) < len(smallest_overall):
            smallest_overall = cand
            final_desc = label
        if len(cand) <= target_limit:
            if best_under_target is None or len(cand) > len(best_under_target):
                best_under_target = cand
                final_desc = label
            return True, cand
        return False, cand

    # Stage 1: Fast Lossless pass (font subsetting + object streams + metadata scrub, NO clean_pages!)
    ll_len = len(input_bytes)
    try:
        d_ll = pymupdf.open(stream=input_bytes, filetype="pdf")
        try:
            is_enc = bool(d_ll.is_encrypted)
            perms = d_ll.permissions
            if is_enc and password:
                d_ll.authenticate(password)
            d_ll.scrub(attached_files=True, clean_pages=False, embedded_files=False, xml_metadata=True)
            ll_bytes = _save_pdf_optimized(d_ll, is_orig_enc=is_enc, password=password, orig_perms=perms, subset_fonts=bool(subset_fonts), fast_mode=True)
            ll_len = len(ll_bytes)
            _log(f"  [Stage 1 Lossless] Font subset + Object streams + Metadata scrub -> {ll_len/1024.0:.2f} KB")
            if ll_len < len(smallest_overall):
                smallest_overall = ll_bytes
                final_desc = "Stage 1 Lossless"
            if ll_len <= target_limit:
                best_under_target = ll_bytes
                final_desc = "Stage 1 Lossless (Zero Image Loss)"
        finally:
            d_ll.close()
    except Exception as e_ll:
        log_diagnostic_exception("Stage 1 lossless optimization", "compress_pdf_bytes", e_ll, log_fn=_log)

    # Smart Ratio-Guided Tier Selection (jumps straight to the realistic tier instead of wasting 12 passes!)
    if best_under_target is None and img_count_fast > 0:
        needed_ratio = target_limit / float(max(1, ll_len))
        all_tiers = [
            # (label, quality, dpi, color_mode, scale, flatten_alpha)
            ("Color High",          70, 150, 'color',      1.00, False),
            ("Color Balanced",      45, 140, 'color',      0.90, False),
            ("Color Compact",       28, 110, 'color',      0.75, False),
            ("Color Ultra",         16,  90, 'color',      0.60, True),
            ("Extreme Color 72DPI", 10,  72, 'color',      0.50, True),
            ("Extreme Color 48DPI",  6,  48, 'color',      0.32, True),
            ("Extreme Gray 60DPI",  10,  60, 'grayscale',  0.42, True),
            ("Extreme B&W 72DPI",   10,  72, 'monochrome', 0.48, True),
        ]
        # Start near the estimated tier so we converge in 2-3 passes instead of 8-12!
        if needed_ratio >= 0.78:
            start_idx = 0
        elif needed_ratio >= 0.55:
            start_idx = 1
        elif needed_ratio >= 0.35:
            start_idx = 2
        elif needed_ratio >= 0.22:
            start_idx = 3
        else:
            start_idx = 4

        prev_fail_tier = None
        for idx_t in range(start_idx, len(all_tiers)):
            if (_time.monotonic() - start_ts) >= max_search_seconds:
                _log("  [Time Guard] Returning best achieved compression within time budget.")
                break
            label, q, dpi, cm, sc, fl_a = all_tiers[idx_t]
            hit, _ = _try_candidate(label, q, dpi, cm, sc, flatten_alpha=fl_a, scrub=True)
            if hit:
                # If we jumped directly onto a passing tier and still have time, try 1 higher-quality refinement!
                if prev_fail_tier is None and idx_t > 0 and (_time.monotonic() - start_ts) < (max_search_seconds * 0.6):
                    hi = all_tiers[idx_t - 1]
                    _try_candidate(hi[0] + " (Boost)", hi[1], hi[2], hi[3], hi[4], flatten_alpha=hi[5], scrub=True)
                elif prev_fail_tier is not None and cm == prev_fail_tier[3] and (_time.monotonic() - start_ts) < (max_search_seconds * 0.7):
                    mid_q = int((prev_fail_tier[1] + q) / 2)
                    mid_dpi = int((prev_fail_tier[2] + dpi) / 2)
                    mid_sc = round((prev_fail_tier[4] + sc) / 2.0, 2)
                    if mid_q > q + 3:
                        _try_candidate("Refined", mid_q, mid_dpi, cm, mid_sc, flatten_alpha=fl_a, scrub=True)
                break
            prev_fail_tier = (label, q, dpi, cm, sc, fl_a)

    if best_under_target is not None:
        compressed_data = best_under_target
        achieved_within_target = True
    else:
        compressed_data = smallest_overall
        achieved_within_target = len(compressed_data) <= target_limit

    new_size_kb = len(compressed_data) / 1024.0
    reduction = round(((orig_size_kb - new_size_kb) / orig_size_kb) * 100.0, 2) if orig_size_kb > 0 else 0.0

    _log("----------------------- FINAL SUMMARY -----------------------")
    _log(f"Original File Size   : {orig_size_kb:.2f} KB")
    _log(f"Compressed File Size : {new_size_kb:.2f} KB ({-reduction:+.1f}%) in {_time.monotonic()-start_ts:.1f}s")
    _log(f"Strategy Selected    : {final_desc}")
    _log(f"Target Status        : {'STRICT TARGET MET' if achieved_within_target else 'PHYSICAL FLOOR REACHED'}")
    _log("=============================================================")

    return compressed_data, orig_size_kb, new_size_kb, reduction, achieved_within_target


def process_pdf_path(input_path, quality_level=40, sharpen_factor=0.0, bg_factor=1.0):
    abs_input_path = os.path.abspath(input_path)
    files_to_compress = []

    if os.path.isfile(abs_input_path):
        is_pdf = abs_input_path.lower().endswith('.pdf')
        is_img = abs_input_path.lower().endswith(VALID_IMAGE_EXTENSIONS)
        if not is_pdf and not is_img:
            print("Error: The provided file is not a PDF or a valid image file.")
            return
        files_to_compress.append((0, abs_input_path, is_img))
        base_dir = os.path.dirname(abs_input_path)
        file_name_without_ext = os.path.splitext(os.path.basename(abs_input_path))[0]
        output_dir = os.path.join(base_dir, "output")
        final_output = os.path.join(output_dir, f"{file_name_without_ext}_compressed.pdf")
    elif os.path.isdir(abs_input_path):
        all_files = [
            f for f in os.listdir(abs_input_path)
            if f.lower().endswith('.pdf') or f.lower().endswith(VALID_IMAGE_EXTENSIONS)
        ]
        if not all_files:
            print("Error: No PDF or valid image files found in the directory.")
            return
        numbered_files = []
        for filename in all_files:
            file_num = extract_leading_number(filename)
            if file_num is None or not (0 <= file_num <= 99):
                print(f"Error: {filename} is not with number.")
                return
            full_path = os.path.join(abs_input_path, filename)
            is_img = filename.lower().endswith(VALID_IMAGE_EXTENSIONS)
            numbered_files.append((file_num, full_path, is_img))
        numbered_files.sort(key=lambda x: x)
        files_to_compress = numbered_files
        folder_name = os.path.basename(abs_input_path)
        output_dir = os.path.join(abs_input_path, "output")
        final_output = os.path.join(output_dir, f"{folder_name}_compressed.pdf")
    else:
        print("Error: The input path does not exist.")
        return

    os.makedirs(output_dir, exist_ok=True)
    try:
        combined_doc = pymupdf.open()
        for file_info in files_to_compress:
            file_path = file_info[1]
            is_image = file_info[2]
            if is_image:
                img_doc = pymupdf.open(file_path)
                pdf_bytes = img_doc.convert_to_pdf()
                img_doc.close()
                src = pymupdf.open("pdf", pdf_bytes)
                combined_doc.insert_pdf(src)
                src.close()
            else:
                src = pymupdf.open(file_path)
                combined_doc.insert_pdf(src)
                src.close()

        raw_combined = combined_doc.tobytes()
        combined_doc.close()

        compressed_bytes, orig_kb, new_kb, red, _ = compress_pdf_bytes(
            raw_combined,
            quality_level=quality_level,
            sharpen_factor=sharpen_factor,
            bg_factor=bg_factor
        )
        with open(final_output, "wb") as f_out:
            f_out.write(compressed_bytes)

        print(f"\nSuccess! {orig_kb:.2f} KB -> {new_kb:.2f} KB (-{red:.1f}%)")
    except Exception as e:
        print(f"An error occurred during compression: {e}")


if __name__ == '__main__':
    print("compress_pdf.py loaded as Smart Adobe-style PyMuPDF compression engine.")
