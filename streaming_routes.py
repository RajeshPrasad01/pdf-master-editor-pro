"""
PDF Master Editor Pro — Phase 2 Streaming HTTP Routes & Delta Mutation Handlers.
Handles /api/streaming/config, /api/docs/* (init, upload-chunk, finalize,
merge-finalize, overlay, structure, undo, redo, assemble, manifest, page, stream),
plus zero-Base64 docId fast paths for extract-page-text, save-text-edit,
update-text-spans, reflow-shift, and move-pdf-region.
"""

import json
import os
import re
from urllib.parse import parse_qs, urlparse

import pymupdf

import streaming_store


_DOC_GET_RE = re.compile(r'^/api/docs/([a-zA-Z0-9_-]{4,80})/(manifest|stream|download|page/([a-zA-Z0-9_-]{4,80}))$')


def _send_json(handler, status: int, body: dict):
    raw = json.dumps(body, ensure_ascii=False).encode('utf-8')
    handler.send_response(status)
    handler.send_header('Content-Type', 'application/json')
    handler.send_header('Content-Length', str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def _read_json_payload(handler, content_length: int, pre_parsed_payload=None) -> dict:
    if isinstance(pre_parsed_payload, dict):
        return pre_parsed_payload
    if content_length <= 0:
        return {}
    raw = handler.rfile.read(content_length)
    if not raw:
        return {}
    return json.loads(raw.decode('utf-8'))


def _build_page_urls(doc_id: str, page_uids: list, rev: int) -> dict:
    return {uid: f'/api/docs/{doc_id}/page/{uid}?rev={rev}' for uid in page_uids}


def handle_get_route(handler, clean_path: str) -> bool:
    """Returns True if the GET route was handled by the streaming module."""
    if clean_path == '/api/streaming/config':
        _send_json(handler, 200, {'success': True, **streaming_store.get_streaming_config()})
        return True

    m = _DOC_GET_RE.match(clean_path)
    if not m:
        return False

    parsed = urlparse(handler.path)
    params = parse_qs(parsed.query)
    q_token = params.get('token', [None])[0]
    verified_sid = handler._resolve_verified_session(query_token=q_token)
    if not verified_sid:
        _send_json(handler, 401, {'success': False, 'code': 'AUTH_REQUIRED', 'error': 'Valid session token required.'})
        return True

    doc_id = m.group(1)
    action = m.group(2)
    page_uid = m.group(3)
    password = params.get('password', [None])[0]

    try:
        if action == 'manifest':
            _, manifest = streaming_store.load_manifest(verified_sid, doc_id)
            _send_json(handler, 200, {
                'success': True,
                'docId': doc_id,
                'rev': manifest.get('rev', 1),
                'filename': manifest.get('filename', 'document.pdf'),
                'fileSize': manifest.get('baseSize', 0),
                'pageCount': len(manifest.get('pages', [])),
                'isEncrypted': manifest.get('isEncrypted', False),
                'permissions': manifest.get('permissions', {}),
                'pages': manifest.get('pages', []),
                'overlays': manifest.get('overlays', {}),
                'undoCursor': manifest.get('undoCursor', 0),
                'historyCount': manifest.get('historyCount', 0),
                'canUndo': manifest.get('undoCursor', 0) > 0,
                'canRedo': manifest.get('undoCursor', 0) < manifest.get('historyCount', 0),
            })
            return True

        if action.startswith('page/') and page_uid:
            rel_path, raw_bytes, _, _ = streaming_store.get_single_page_file_or_bytes(
                verified_sid, doc_id, page_uid=page_uid, password=password
            )
            streaming_store.serve_pdf_file_or_bytes(
                handler, verified_sid, doc_id, rel_path=rel_path, raw_bytes=raw_bytes
            )
            return True

        if action in ('stream', 'download'):
            source_mode = (params.get('source', ['base'])[0] or 'base').lower()
            use_saved = (params.get('saved', ['0'])[0] == '1')
            as_attachment = (action == 'download') or (params.get('download', ['0'])[0] == '1')
            _, manifest = streaming_store.load_manifest(verified_sid, doc_id)
            if use_saved and manifest.get('lastSavedFile'):
                rel_path = manifest['lastSavedFile']
            elif source_mode == 'assembled' or action == 'download':
                rel_path, _, manifest = streaming_store.assemble_document_to_file(
                    verified_sid, doc_id, password=password
                )
            else:
                rel_path = manifest.get('baseFile', 'base.pdf')
            req_fname = (params.get('filename', [None])[0] or '').strip()
            safe_fname = ''
            if req_fname:
                safe_fname = os.path.basename(req_fname.replace('\\', '/'))
                safe_fname = re.sub(r'[\r\n"<>|:*?]+', '', safe_fname).strip()
                if safe_fname and not safe_fname.lower().endswith('.pdf'):
                    safe_fname += '.pdf'
            streaming_store.serve_pdf_file_or_bytes(
                handler,
                verified_sid,
                doc_id,
                rel_path=rel_path,
                filename=(safe_fname or manifest.get('filename', 'document.pdf')),
                as_attachment=as_attachment,
            )
            return True
    except FileNotFoundError as fnf:
        _send_json(handler, 404, {'success': False, 'error': str(fnf)})
        return True
    except (ValueError, IndexError, PermissionError) as ve:
        _send_json(handler, 400, {'success': False, 'error': str(ve)})
        return True
    except Exception as exc:
        _send_json(handler, 500, {'success': False, 'error': str(exc)})
        return True

    return False


def _handle_doc_text_edit(handler, payload: dict, verified_sid: str, hooks: dict):
    doc_id = payload.get('docId')
    password = payload.get('password', None)
    doc_dir, manifest = streaming_store.load_manifest(verified_sid, doc_id)

    updates = payload.get('updates', [])
    if not updates:
        o_bbox = payload.get('bbox', payload.get('originalBbox', []))
        if o_bbox:
            updates = [{
                'pageIndex': int(payload.get('pageIndex', payload.get('page_index', 0))),
                'spanId': payload.get('spanId', payload.get('span_id', '')),
                'blockId': payload.get('blockId', payload.get('block_id', '')),
                'isBlock': bool(payload.get('isBlock', False)),
                'originalText': payload.get('originalText', payload.get('original_text', '')),
                'newText': payload.get('newText', payload.get('new_text', payload.get('text', ''))),
                'runs': payload.get('runs', payload.get('chunks', [])),
                'chunks': payload.get('chunks', payload.get('runs', [])),
                'bbox': o_bbox,
                'origin': payload.get('origin', []),
                'size': payload.get('size', payload.get('fontSize', 12)),
                'font': payload.get('font', payload.get('fontName', 'helv')),
                'color': payload.get('color', '#000000'),
                'flags': payload.get('flags', 0),
                'isBold': bool(payload.get('isBold', False)),
                'isItalic': bool(payload.get('isItalic', False)),
                'underline': payload.get('underline'),
                'strikethrough': payload.get('strikethrough'),
            }]
    elif payload.get('runs') or payload.get('chunks'):
        for u in updates:
            if 'runs' not in u and 'chunks' not in u:
                u['runs'] = payload.get('runs', payload.get('chunks', []))
                u['chunks'] = payload.get('chunks', payload.get('runs', []))
            if 'isBlock' not in u and payload.get('isBlock'):
                u['isBlock'] = bool(payload.get('isBlock'))
            if 'blockId' not in u and payload.get('blockId'):
                u['blockId'] = payload.get('blockId')

    req_page_uid = payload.get('pageUid')
    req_page_idx = payload.get('pageIndex', updates[0].get('pageIndex', 0) if updates else 0)
    page_idx, page_entry = streaming_store.resolve_page_entry(manifest, page_uid=req_page_uid, page_index=req_page_idx)
    page_uid = page_entry['pageUid']

    local_updates = [dict(u, pageIndex=0) for u in updates]
    surgical_fn = hooks['surgical_update_page_text_spans']

    # Fast 1-page delta execution (~35 ms, ~5 MB RAM)
    work_doc = streaming_store.open_single_page_doc(doc_dir, page_entry, password=password)
    used_window = False
    reflow_stats = {'pagesShifted': [], 'overflowPagesAdded': 0, 'bandsMoved': 0, 'linksMoved': 0}
    count = 0
    try:
        count = surgical_fn(work_doc, local_updates, reflow_stats_out=reflow_stats)
        needs_cascade = (len(work_doc) > 1 or int(reflow_stats.get('overflowPagesAdded', 0)) > 0)
        if not needs_cascade:
            # Handle optional deleted_annotations on the single page
            deleted_annotations = payload.get('deletedAnnotations', [])
            if deleted_annotations and len(work_doc) > 0:
                pg0 = work_doc[0]
                for del_ann in deleted_annotations:
                    orig_bbox = del_ann.get('originalBbox')
                    if orig_bbox and len(orig_bbox) == 4:
                        for annot in list(pg0.annots()):
                            ar = annot.rect
                            if abs(ar.x0 - float(orig_bbox[0])) <= 4.0 and abs(ar.y0 - float(orig_bbox[1])) <= 4.0:
                                pg0.delete_annot(annot)
                                break

            page_words = [
                {'bbox': [float(w[0]), float(w[1]), float(w[2]), float(w[3])], 'word': str(w[4]), 'block': int(w[5]), 'line': int(w[6])}
                for w in work_doc[0].get_text('words')
            ]
            slice_bytes, slice_meta = streaming_store.extract_single_page_slice_bytes(work_doc, 0)
            commit_res = streaming_store.commit_page_overrides(
                verified_sid,
                doc_id,
                {page_uid: (slice_bytes, slice_meta)},
                action_name='TEXT_EDIT',
                details=f'Updated {count} text span(s) on Page {page_idx + 1}',
            )
            hooks['append_session_action'](
                verified_sid, 'TEXT_EDIT', f'Updated {count} text spans (streaming delta)', page_index=page_idx, source='server_edit'
            )
            _send_json(handler, 200, {
                'success': True,
                'streamingDelta': True,
                'docId': doc_id,
                'rev': commit_res['rev'],
                'pageUid': page_uid,
                'pageIndex': page_idx,
                'affectedPageUids': commit_res['affectedPageUids'],
                'affectedPageIndices': commit_res['affectedPageIndices'],
                'pageUrls': _build_page_urls(doc_id, commit_res['affectedPageUids'], commit_res['rev']),
                'modifiedCount': count,
                'updatedCount': count,
                'pageCount': commit_res['pageCount'],
                'canUndo': commit_res['canUndo'],
                'canRedo': commit_res['canRedo'],
                'reflowStats': reflow_stats,
                'words': page_words,
            })
            return
        used_window = True
    finally:
        work_doc.close()

    # Lazy Sliding-Window Cross-Page Cascade
    if used_window:
        total_pages = len(manifest.get('pages', []))
        win_end = min(total_pages, page_idx + 5)
        win_indices = list(range(page_idx, win_end))
        win_uids = [manifest['pages'][i]['pageUid'] for i in win_indices]
        win_doc = streaming_store.open_page_window_doc(doc_dir, manifest, win_indices, password=password)
        reflow_stats = {'pagesShifted': [], 'overflowPagesAdded': 0, 'bandsMoved': 0, 'linksMoved': 0, 'pageNumOffset': page_idx, 'logicalTotalPages': total_pages}
        try:
            count = surgical_fn(win_doc, [dict(u, pageIndex=0) for u in updates], reflow_stats_out=reflow_stats)
            page_words = [
                {'bbox': [float(w[0]), float(w[1]), float(w[2]), float(w[3])], 'word': str(w[4]), 'block': int(w[5]), 'line': int(w[6])}
                for w in win_doc[0].get_text('words')
            ]
            shifted_local = {0}
            for p1 in (reflow_stats.get('pagesShifted') or []):
                li = int(p1) - 1
                if 0 <= li < len(win_uids):
                    shifted_local.add(li)
            overrides_map = {}
            for li in sorted(shifted_local):
                if li < len(win_doc) and li < len(win_uids):
                    overrides_map[win_uids[li]] = streaming_store.extract_single_page_slice_bytes(win_doc, li)
            overflow_bytes = []
            for extra_i in range(len(win_uids), len(win_doc)):
                overflow_bytes.append(streaming_store.extract_single_page_slice_bytes(win_doc, extra_i))

            # Translate window-local 1-based pagesShifted back to document-global
            reflow_stats['pagesShifted'] = sorted({page_idx + li + 1 for li in shifted_local})
            reflow_stats['overflowPagesAdded'] = len(overflow_bytes)

            commit_res = streaming_store.commit_page_overrides(
                verified_sid,
                doc_id,
                overrides_map,
                action_name='TEXT_EDIT_REFLOW',
                details=f'Updated {count} span(s) with lazy cross-page reflow across {len(overrides_map)} page(s)',
                insert_overflow_after_uid=win_uids[-1] if win_uids else page_uid,
                overflow_pages_bytes=overflow_bytes,
            )
            hooks['append_session_action'](
                verified_sid, 'TEXT_EDIT', f'Updated {count} text spans (lazy window cascade)', page_index=page_idx, source='server_edit'
            )
            _send_json(handler, 200, {
                'success': True,
                'streamingDelta': True,
                'docId': doc_id,
                'rev': commit_res['rev'],
                'pageUid': page_uid,
                'pageIndex': page_idx,
                'affectedPageUids': commit_res['affectedPageUids'],
                'affectedPageIndices': commit_res['affectedPageIndices'],
                'addedPages': commit_res['addedPages'],
                'pageUrls': _build_page_urls(doc_id, commit_res['affectedPageUids'], commit_res['rev']),
                'modifiedCount': count,
                'updatedCount': count,
                'pageCount': commit_res['pageCount'],
                'canUndo': commit_res['canUndo'],
                'canRedo': commit_res['canRedo'],
                'reflowStats': reflow_stats,
                'words': page_words,
            })
        finally:
            win_doc.close()


def _run_reflow_action_on_doc(doc, local_idx: int, action: str, payload: dict, line_bbox, reflow_stats: dict, hooks: dict, allow_cross_page: bool) -> dict:
    extra_result = {}
    if action == 'push_down':
        delta_y = float(payload.get('deltaY', 16.0) or 16.0)
        split_y = float(payload.get('splitY', line_bbox[1] if line_bbox else 42.0))
        hooks['_reflow_push_down'](doc, local_idx, split_y=split_y, delta_y=delta_y, line_bbox=line_bbox, stats=reflow_stats)
    elif action == 'delete_line':
        if not line_bbox:
            raise ValueError('lineBbox is required for delete_line')
        hooks['_reflow_delete_line'](doc, local_idx, line_bbox=line_bbox, pull_up=bool(payload.get('pullUp', True)), cross_page=allow_cross_page and bool(payload.get('crossPage', False)), stats=reflow_stats)
    elif action == 'close_gap':
        target_y = float(payload.get('targetY', line_bbox[1] if line_bbox else 42.0))
        hooks['_reflow_close_gap'](doc, local_idx, target_y=target_y, line_bbox=line_bbox, cross_page=allow_cross_page and bool(payload.get('crossPage', True)), stats=reflow_stats)
    elif action == 'align_heading':
        hooks['_reflow_align_headings'](doc, local_idx, line_bbox=line_bbox, stats=reflow_stats)
    elif action == 'align_horizontal':
        if not line_bbox:
            raise ValueError('lineBbox is required for align_horizontal')
        extra_result = hooks['_reflow_align_horizontal'](
            doc,
            local_idx,
            line_bbox=line_bbox,
            mode=str(payload.get('mode', 'left')).strip().lower(),
            step_pt=float(payload.get('stepPt', 18.0) or 18.0),
            scope=str(payload.get('scope', 'line')).strip().lower(),
            stats=reflow_stats,
        )
    elif action == 'join_prev_line':
        if not line_bbox:
            raise ValueError('lineBbox is required for join_prev_line')
        hooks['_reflow_join_prev_line'](doc, local_idx, line_bbox=line_bbox, stats=reflow_stats)
    return extra_result


def _handle_doc_reflow_shift(handler, payload: dict, verified_sid: str, hooks: dict):
    doc_id = payload.get('docId')
    password = payload.get('password', None)
    action = str(payload.get('action', '')).strip().lower()
    allowed = {'push_down', 'delete_line', 'close_gap', 'align_heading', 'align_horizontal', 'join_prev_line'}
    if action not in allowed:
        _send_json(handler, 400, {'success': False, 'error': f'Unsupported reflow action: {action}'})
        return

    line_bbox = payload.get('lineBbox') or payload.get('bbox') or None
    if line_bbox and (not isinstance(line_bbox, list) or len(line_bbox) < 4):
        line_bbox = None

    doc_dir, manifest = streaming_store.load_manifest(verified_sid, doc_id)
    page_idx, page_entry = streaming_store.resolve_page_entry(
        manifest, page_uid=payload.get('pageUid'), page_index=payload.get('pageIndex', 0)
    )
    page_uid = page_entry['pageUid']
    total_pages = len(manifest.get('pages', []))

    # Fast 1-page delta execution
    work_doc = streaming_store.open_single_page_doc(doc_dir, page_entry, password=password)
    reflow_stats = {'pagesShifted': [], 'overflowPagesAdded': 0, 'bandsMoved': 0, 'linksMoved': 0, 'headingsKeptWithNext': 0, 'crossPagePulled': 0, 'pageNumOffset': page_idx, 'logicalTotalPages': total_pages}
    needs_window = False
    extra_result = {}
    try:
        extra_result = _run_reflow_action_on_doc(work_doc, 0, action, payload, line_bbox, reflow_stats, hooks, allow_cross_page=False)
        needs_window = (
            len(work_doc) > 1
            or int(reflow_stats.get('overflowPagesAdded', 0)) > 0
            or (action == 'close_gap' and reflow_stats.get('bandsMoved', 0) == 0 and page_idx + 1 < total_pages and bool(payload.get('allowCrossPageRetry', True)))
            or (action == 'align_heading' and bool(reflow_stats.get('needsNextPage')) and page_idx + 1 < total_pages)
        )
        if not needs_window:
            slice_bytes, slice_meta = streaming_store.extract_single_page_slice_bytes(work_doc, 0)
            commit_res = streaming_store.commit_page_overrides(
                verified_sid,
                doc_id,
                {page_uid: (slice_bytes, slice_meta)},
                action_name=f'REFLOW_{action.upper()}',
                details=f'Reflow ({action}) on Page {page_idx + 1}',
            )
            shifted_bands = []
            if action == 'push_down':
                dy = float(payload.get('deltaY', 16.0) or 16.0)
                sy = float(payload.get('splitY', line_bbox[1] if line_bbox else 42.0))
                shifted_bands.append({'pageUid': page_uid, 'fromY0': sy, 'fromY1': float(page_entry.get('height', 841.89)), 'dy': dy})
            elif action in ('close_gap', 'delete_line') and reflow_stats.get('gapClosedPt'):
                dy = -float(reflow_stats.get('gapClosedPt', 0.0))
                sy = float(payload.get('targetY', line_bbox[1] if line_bbox else 42.0))
                shifted_bands.append({'pageUid': page_uid, 'fromY0': sy, 'fromY1': float(page_entry.get('height', 841.89)), 'dy': dy})

            resp = {
                'success': True,
                'streamingDelta': True,
                'action': action,
                'docId': doc_id,
                'rev': commit_res['rev'],
                'pageUid': page_uid,
                'pageIndex': page_idx,
                'affectedPageUids': commit_res['affectedPageUids'],
                'affectedPageIndices': commit_res['affectedPageIndices'],
                'pageUrls': _build_page_urls(doc_id, commit_res['affectedPageUids'], commit_res['rev']),
                'pageCount': commit_res['pageCount'],
                'canUndo': commit_res['canUndo'],
                'canRedo': commit_res['canRedo'],
                'reflowStats': reflow_stats,
                'shiftedBands': shifted_bands,
            }
            if extra_result:
                resp.update({
                    'moved': extra_result.get('moved', False),
                    'dx': extra_result.get('dx', 0.0),
                    'newX0': extra_result.get('newX0'),
                    'updatedBbox': extra_result.get('updatedBbox'),
                    'linesMoved': extra_result.get('linesMoved', 0),
                })
            _send_json(handler, 200, resp)
            return
    finally:
        work_doc.close()

    # Lazy Sliding-Window Cross-Page Cascade
    win_end = min(total_pages, page_idx + 5)
    win_indices = list(range(page_idx, win_end))
    win_uids = [manifest['pages'][i]['pageUid'] for i in win_indices]
    win_doc = streaming_store.open_page_window_doc(doc_dir, manifest, win_indices, password=password)
    reflow_stats = {'pagesShifted': [], 'overflowPagesAdded': 0, 'bandsMoved': 0, 'linksMoved': 0, 'headingsKeptWithNext': 0, 'crossPagePulled': 0, 'pageNumOffset': page_idx, 'logicalTotalPages': total_pages}
    try:
        extra_result = _run_reflow_action_on_doc(win_doc, 0, action, payload, line_bbox, reflow_stats, hooks, allow_cross_page=True)
        shifted_local = {0}
        if action in ('close_gap', 'align_heading', 'delete_line') and len(win_uids) > 1:
            shifted_local.add(1)
        for p1 in (reflow_stats.get('pagesShifted') or []):
            li = int(p1) - 1
            if 0 <= li < len(win_uids):
                shifted_local.add(li)
        overrides_map = {}
        for li in sorted(shifted_local):
            if li < len(win_doc) and li < len(win_uids):
                overrides_map[win_uids[li]] = streaming_store.extract_single_page_slice_bytes(win_doc, li)
        overflow_bytes = [
            streaming_store.extract_single_page_slice_bytes(win_doc, extra_i)
            for extra_i in range(len(win_uids), len(win_doc))
        ]
        reflow_stats['pagesShifted'] = sorted({page_idx + li + 1 for li in shifted_local})
        reflow_stats['overflowPagesAdded'] = len(overflow_bytes)

        commit_res = streaming_store.commit_page_overrides(
            verified_sid,
            doc_id,
            overrides_map,
            action_name=f'REFLOW_{action.upper()}',
            details=f'Lazy cross-page reflow ({action}) across {len(overrides_map)} page(s)',
            insert_overflow_after_uid=win_uids[-1] if win_uids else page_uid,
            overflow_pages_bytes=overflow_bytes,
        )
        resp = {
            'success': True,
            'streamingDelta': True,
            'action': action,
            'docId': doc_id,
            'rev': commit_res['rev'],
            'pageUid': page_uid,
            'pageIndex': page_idx,
            'affectedPageUids': commit_res['affectedPageUids'],
            'affectedPageIndices': commit_res['affectedPageIndices'],
            'addedPages': commit_res['addedPages'],
            'pageUrls': _build_page_urls(doc_id, commit_res['affectedPageUids'], commit_res['rev']),
            'pageCount': commit_res['pageCount'],
            'canUndo': commit_res['canUndo'],
            'canRedo': commit_res['canRedo'],
            'reflowStats': reflow_stats,
            'shiftedBands': [],
        }
        if extra_result:
            resp.update({
                'moved': extra_result.get('moved', False),
                'dx': extra_result.get('dx', 0.0),
                'newX0': extra_result.get('newX0'),
                'updatedBbox': extra_result.get('updatedBbox'),
                'linesMoved': extra_result.get('linesMoved', 0),
            })
        _send_json(handler, 200, resp)
    finally:
        win_doc.close()


def handle_post_route(handler, clean_path: str, content_length: int, verified_sid: str, pre_parsed_payload=None, hooks: dict = None) -> bool:
    """Returns True if the POST route was handled by the streaming module."""
    hooks = hooks or {}

    # 1. Binary Chunk Upload (zero Base64 overhead)
    if clean_path == '/api/docs/upload-chunk':
        try:
            doc_id = handler.headers.get('X-Doc-Id', '').strip()
            upload_id = handler.headers.get('X-Upload-Id', '').strip()
            chunk_index = int(handler.headers.get('X-Chunk-Index', '0') or '0')
            total_chunks = int(handler.headers.get('X-Total-Chunks', '1') or '1')
            raw_off = handler.headers.get('X-Chunk-Offset', '').strip()
            chunk_offset = int(raw_off) if raw_off.isdigit() else None
            chunk_bytes = handler.rfile.read(content_length) if content_length > 0 else b''
            res = streaming_store.write_upload_chunk(
                verified_sid, doc_id, upload_id, chunk_index, total_chunks, chunk_bytes, chunk_offset=chunk_offset
            )
            _send_json(handler, 200, res)
        except streaming_store.StateMismatchError as sme:
            _send_json(handler, 409, {'success': False, 'code': 'STATE_MISMATCH', 'error': str(sme)})
        except FileNotFoundError as fnf:
            _send_json(handler, 404, {'success': False, 'error': str(fnf)})
        except (ValueError, PermissionError) as ve:
            _send_json(handler, 400, {'success': False, 'error': str(ve)})
        except MemoryError as me:
            _send_json(handler, 507, {'success': False, 'error': str(me)})
        except Exception as exc:
            _send_json(handler, 500, {'success': False, 'error': str(exc)})
        return True

    # 2. Core /api/docs/* JSON Lifecycle, Overlay, Structure, Undo/Redo
    if clean_path in (
        '/api/docs/init',
        '/api/docs/finalize',
        '/api/docs/merge-finalize',
        '/api/docs/overlay',
        '/api/docs/page-override',
        '/api/docs/structure',
        '/api/docs/undo',
        '/api/docs/redo',
        '/api/docs/assemble',
        '/api/docs/save',
        '/api/docs/sanitize-scan',
        '/api/sandbox/probe',
    ):
        try:
            payload = _read_json_payload(handler, content_length, pre_parsed_payload)
            if clean_path == '/api/docs/init':
                res = streaming_store.init_upload(
                    verified_sid,
                    filename=payload.get('filename', 'document.pdf'),
                    file_size=int(payload.get('fileSize', 0) or 0),
                    purpose=payload.get('purpose', 'base'),
                    doc_id=payload.get('docId'),
                )
                _send_json(handler, 200, res)
            elif clean_path == '/api/docs/finalize':
                res = streaming_store.finalize_upload(
                    verified_sid,
                    doc_id=payload.get('docId'),
                    upload_id=payload.get('uploadId'),
                    password=payload.get('password'),
                )
                audit_fn = hooks.get('append_session_action', lambda *a, **k: None)
                audit_fn(
                    verified_sid,
                    'STREAMING_DOC_OPEN',
                    f"Initialized streaming doc {res['docId']} ({res['pageCount']} pages, {round(res['fileSize']/1024, 1)} KB, linearized={res.get('isLinearized')})",
                    page_index=0,
                    source='streaming_store',
                )
                sec_rep = res.get('securityReport') or {}
                if sec_rep.get('threatsStripped', 0) > 0:
                    cats = ', '.join(sec_rep.get('categories') or [])
                    audit_fn(
                        verified_sid,
                        'SECURITY_SCRIPT_SANITIZED',
                        f"Auto-stripped {sec_rep['threatsStripped']} active script/trigger item(s) on Open ({cats})",
                        page_index=0,
                        source='pdf_sanitizer',
                    )
                _send_json(handler, 200, res)
            elif clean_path == '/api/docs/merge-finalize':
                res = streaming_store.finalize_merge_upload(
                    verified_sid,
                    doc_id=payload.get('docId'),
                    upload_id=payload.get('uploadId'),
                    insert_index=int(payload.get('insertIndex', -1)),
                    password=payload.get('password'),
                )
                sec_rep = res.get('securityReport') or {}
                if sec_rep.get('threatsStripped', 0) > 0:
                    cats = ', '.join(sec_rep.get('categories') or [])
                    hooks.get('append_session_action', lambda *a, **k: None)(
                        verified_sid,
                        'SECURITY_SCRIPT_SANITIZED',
                        f"Auto-stripped {sec_rep['threatsStripped']} active script/trigger item(s) on + PDF Append ({cats})",
                        page_index=max(0, int(res.get('insertIndex', 0))),
                        source='pdf_sanitizer',
                    )
                _send_json(handler, 200, res)
            elif clean_path == '/api/docs/overlay':
                res = streaming_store.save_overlay(
                    verified_sid,
                    doc_id=payload.get('docId'),
                    page_uid=payload.get('pageUid'),
                    overlay_data=payload.get('overlay') or {'version': 1, 'objects': []},
                    record_undo=bool(payload.get('recordUndo', False)),
                )
                _send_json(handler, 200, res)
            elif clean_path == '/api/docs/page-override':
                import base64 as _b64
                doc_id = payload.get('docId')
                page_uid = payload.get('pageUid')
                raw_b64 = str(payload.get('pdfBase64') or payload.get('pdf_base64') or '')
                if ',' in raw_b64:
                    raw_b64 = raw_b64.split(',', 1)[1]
                if not raw_b64:
                    raise ValueError('pdfBase64 is required for /api/docs/page-override')
                raw_pdf = _b64.b64decode(raw_b64)
                tmp_doc = pymupdf.open(stream=raw_pdf, filetype='pdf')
                try:
                    if len(tmp_doc) < 1:
                        raise ValueError('Empty PDF passed to /api/docs/page-override')
                    src_idx = int(payload.get('sourcePageIndex', 0) or 0)
                    src_idx = max(0, min(src_idx, len(tmp_doc) - 1))
                    slice_bytes, slice_meta = streaming_store.extract_single_page_slice_bytes(tmp_doc, src_idx)
                finally:
                    tmp_doc.close()
                commit_res = streaming_store.commit_page_overrides(
                    verified_sid,
                    doc_id,
                    {page_uid: (slice_bytes, slice_meta)},
                    action_name=str(payload.get('action') or 'CLIENT_PAGE_SYNC'),
                    details=str(payload.get('details') or f'Synced mutated page {page_uid}'),
                    mark_redacted=bool(payload.get('markRedacted', False)),
                )
                _send_json(handler, 200, {'success': True, 'docId': doc_id, **commit_res})
            elif clean_path == '/api/docs/structure':
                res = streaming_store.apply_structure_op(
                    verified_sid,
                    doc_id=payload.get('docId'),
                    op=payload.get('op'),
                    params=payload,
                )
                _send_json(handler, 200, res)
            elif clean_path in ('/api/docs/undo', '/api/docs/redo'):
                direction = 'undo' if clean_path.endswith('/undo') else 'redo'
                res = streaming_store.step_history(verified_sid, doc_id=payload.get('docId'), direction=direction)
                if res.get('success'):
                    uids = res.get('affectedPageUids') or []
                    res['pageUrls'] = _build_page_urls(payload.get('docId'), uids, res['rev'])
                _send_json(handler, 200 if res.get('success') else 409, res)
            elif clean_path == '/api/docs/assemble':
                rel_path, abs_path, manifest = streaming_store.assemble_document_to_file(
                    verified_sid,
                    doc_id=payload.get('docId'),
                    password=payload.get('password'),
                )
                real_store = os.path.realpath(streaming_store.SESSIONS_DIR)
                norm_abs = os.path.normpath(os.path.realpath(abs_path))
                if not norm_abs.startswith(real_store + os.sep):
                    raise PermissionError('Assembled document escapes store boundary')
                _send_json(handler, 200, {
                    'success': True,
                    'docId': payload.get('docId'),
                    'rev': manifest.get('rev', 1),
                    'fileSize': os.path.getsize(norm_abs),
                    'downloadUrl': f"/api/docs/{payload.get('docId')}/download?rev={manifest.get('rev', 1)}",
                    'streamUrl': f"/api/docs/{payload.get('docId')}/stream?source=assembled&rev={manifest.get('rev', 1)}",
                })
            elif clean_path == '/api/docs/save':
                res = streaming_store.save_document_smart(
                    verified_sid,
                    doc_id=payload.get('docId'),
                    overlays_override=payload.get('overlays'),
                    redactions=payload.get('redactions'),
                    metadata=payload.get('metadata'),
                    password=payload.get('password'),
                    force_full_rebuild=bool(payload.get('forceFullRebuild', False)),
                    expected_pages=payload.get('expectedPages'),
                )
                hooks.get('append_session_action', lambda *a, **k: None)(
                    verified_sid,
                    'STREAMING_DOC_SAVE',
                    f"Saved PDF via {res['strategy']} path ({round(res['fileSize']/1024, 1)} KB, redactions={res.get('redactedCount', 0)})",
                    page_index=0,
                    source='streaming_store',
                )
                _send_json(handler, 200, res)
            elif clean_path == '/api/docs/sanitize-scan':
                doc_dir, manifest = streaming_store.load_manifest(verified_sid, payload.get('docId'))
                base_abs = os.path.join(doc_dir, manifest.get('baseFile', 'base.pdf'))
                import pdf_sanitizer
                rep = pdf_sanitizer.scan_and_sanitize_pdf_file(base_abs, password=payload.get('password'))
                _send_json(handler, 200, {'success': True, 'docId': payload.get('docId'), 'securityReport': rep})
            elif clean_path == '/api/sandbox/probe':
                import job_sandbox
                alloc_mb = int(payload.get('allocMb', 0) or 0)
                mem_limit_mb = int(payload.get('memLimitMb', 64) or 64)
                timeout_sec = float(payload.get('timeoutSec', 15.0) or 15.0)
                try:
                    out = job_sandbox.run_in_sandbox(
                        'job_sandbox',
                        '_probe_allocate_mb',
                        args=(alloc_mb,),
                        mem_limit_mb=mem_limit_mb,
                        timeout_sec=timeout_sec,
                    )
                    _send_json(handler, 200, {'success': True, 'parentPid': os.getpid(), 'childResult': out})
                except job_sandbox.SandboxJobError as sje:
                    _send_json(handler, sje.http_status, {'success': False, 'code': sje.code, 'parentPid': os.getpid(), 'error': str(sje)})
        except streaming_store.StateMismatchError as sme:
            _send_json(handler, 409, {'success': False, 'code': 'STATE_MISMATCH', 'error': str(sme)})
        except FileNotFoundError as fnf:
            _send_json(handler, 404, {'success': False, 'error': str(fnf)})
        except (ValueError, IndexError, PermissionError) as ve:
            _send_json(handler, 400, {'success': False, 'error': str(ve)})
        except MemoryError as me:
            _send_json(handler, 507, {'success': False, 'error': str(me)})
        except Exception as exc:
            if hooks.get('log_server_exception'):
                hooks['log_server_exception'](f'Handling {clean_path}', 'streaming_routes', exc, exc_info=True)
            _send_json(handler, 500, {'success': False, 'error': str(exc)})
        return True

    # 3. Zero-Base64 docId Fast Paths on Existing Core Editing Endpoints
    if clean_path in ('/api/extract-page-text', '/api/save-text-edit', '/api/update-text-spans', '/api/reflow-shift'):
        raw_body = None
        payload = pre_parsed_payload
        if payload is None and content_length > 0:
            raw_body = handler.rfile.read(content_length)
            try:
                payload = json.loads(raw_body.decode('utf-8'))
            except Exception:
                payload = {}
            # Rewind rfile if we do not handle it so legacy server.py reads it
            import io
            handler.rfile = io.BytesIO(raw_body)
        if not isinstance(payload, dict) or not payload.get('docId') or payload.get('pdf_base64') or payload.get('pdfBase64'):
            return False

        try:
            if clean_path == '/api/extract-page-text':
                doc_id = payload['docId']
                password = payload.get('password', None)
                doc_dir, manifest = streaming_store.load_manifest(verified_sid, doc_id)
                page_idx, page_entry = streaming_store.resolve_page_entry(
                    manifest, page_uid=payload.get('pageUid'), page_index=payload.get('pageIndex', payload.get('page_index', 0))
                )
                one_doc = streaming_store.open_single_page_doc(doc_dir, page_entry, password=password)
                containers_summary = {'tables': [], 'boxes': []}
                try:
                    spans, fonts, lines, blocks = hooks['extract_page_text_spans'](one_doc, one_doc[0], page_idx)
                    try:
                        import layout_container_engine as _lce
                        containers_summary = _lce.extract_page_containers_summary(one_doc[0])
                    except Exception:
                        pass
                finally:
                    one_doc.close()
                _send_json(handler, 200, {
                    'success': True,
                    'streamingDelta': True,
                    'docId': doc_id,
                    'pageUid': page_entry['pageUid'],
                    'pageIndex': page_idx,
                    'spans': spans,
                    'lines': lines,
                    'blocks': blocks,
                    'paragraphs': blocks,
                    'fonts': fonts,
                    'containers': containers_summary,
                })
                return True

            if clean_path in ('/api/save-text-edit', '/api/update-text-spans'):
                _handle_doc_text_edit(handler, payload, verified_sid, hooks)
                return True

            if clean_path == '/api/reflow-shift':
                _handle_doc_reflow_shift(handler, payload, verified_sid, hooks)
                return True
        except Exception as exc:
            if hooks.get('log_server_exception'):
                hooks['log_server_exception'](f'Streaming delta {clean_path}', 'streaming_routes', exc, exc_info=True)
            _send_json(handler, 500, {'success': False, 'error': str(exc)})
            return True

    return False
