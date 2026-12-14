"""MaintiDoc — extraction PDF (texte, tableaux, images intégrées).

Fonction extraite de app.py (parse_pdf) pour être réutilisée sans Streamlit.
"""
from __future__ import annotations

import hashlib
import io
import os
import re
from collections import Counter
from pathlib import Path

import pymupdf
from PIL import Image

MIN_IMAGE_SIZE = (120, 85)   # filtre de app.py : icônes et décorations ignorées
# Légende réelle du PDF, p. ex. « FIG-02 : deux chemins… », juste sous ou sur l'image.
CAPTION_RE = re.compile(r'^\s*(FIG(?:URE)?[-\s]?\d+[A-Za-z]?)\s*:', re.IGNORECASE)
CAPTION_MAX_GAP = 40         # points PDF entre l'image et sa légende
# Titre de section numéroté (« 2. Reseau… », « 4.1. Voyants… ») : signe d'une page de contenu.
SECTION_RE = re.compile(r'^\s*\d+(?:\.\d+)*\.\s+[A-ZÀ-Ý]', re.MULTILINE)
IMAGE_ROLE_RULE = 'image-role-v1'

# --- OCR (tâche 2.3) : Tesseract intégré à MuPDF (Pixmap.pdfocr_tobytes) ; seules les données de langue sont
# nécessaires. Exécuté pendant l'ingestion uniquement ; parse_pdf (application, recherche) ne fait jamais d'OCR.
OCR_MODES = ('off', 'auto')
OCR_LANGUAGE = 'fra+eng'
OCR_DPI = 300
OCR_ENGINE = 'mupdf-tesseract (Pixmap.pdfocr_tobytes)'
DEFAULT_TESSDATA = Path(__file__).resolve().parent / 'tessdata'
MEANINGFUL_TEXT_RE = re.compile(r'\w')   # au moins un caractère alphanumérique (pas de seuil inventé)
# --- Mise en page à deux colonnes (tâche 8.1b) : appliquée seulement là où la géométrie de la page la prouve.
TEXT_LAYOUT_RULE = 'two-column-bands-v1'
COLUMN_TOLERANCE = 5          # points PDF : débordement admis d'une ligne sur l'axe médian
COLUMN_LINE_RATIO = 0.3       # ligne « pleine » : largeur ≥ 30 % de la page (exclut cellules et étiquettes de marge)
COLUMN_MIN_LINES = 3          # lignes pleines exigées de CHAQUE côté dans une même bande
RULE_RATIO = 0.6              # filet horizontal séparateur (en-tête, pied de page) : ≥ 60 % de la largeur
BLANK_PIXEL_SPREAD = 8                   # écart max. des niveaux de gris d'un rendu jugé uniforme (page blanche)


class ExtractionError(RuntimeError):
    """Pages illisibles (OCR requis mais indisponible ou sans résultat) : la version ne doit pas être activée."""


def tessdata_dir() -> Path:
    return Path(os.getenv('MAINTIDOC_TESSDATA') or os.getenv('TESSDATA_PREFIX') or DEFAULT_TESSDATA)


def ocr_status(language: str = OCR_LANGUAGE) -> dict:
    """Disponibilité de l'OCR : dossier tessdata et fichiers <langue>.traineddata requis."""
    folder = tessdata_dir()
    langs = language.split('+')
    missing = [l for l in langs if not (folder / f'{l}.traineddata').is_file()]
    files = {l: sha256((folder / f'{l}.traineddata').read_bytes())[:12] for l in langs if l not in missing}
    return {'available': not missing, 'tessdata': str(folder), 'language': language, 'missing': missing,
            'traineddata_sha256': files, 'engine': OCR_ENGINE, 'dpi': OCR_DPI,
            'setup': (f"Copier {', '.join(m + '.traineddata' for m in missing)} (https://github.com/tesseract-ocr/"
                      f"tessdata_best) dans {folder}, ou définir MAINTIDOC_TESSDATA vers un dossier qui les contient.")
            if missing else ''}


def _ocr_page(page, status) -> str:
    tp = page.get_textpage_ocr(language=status['language'], dpi=OCR_DPI, full=True, tessdata=status['tessdata'])
    return page.get_text('text', textpage=tp, sort=True).strip()


def _looks_blank(page) -> bool:
    pix = page.get_pixmap(dpi=36, colorspace=pymupdf.csGRAY)
    return max(pix.samples) - min(pix.samples) <= BLANK_PIXEL_SPREAD


def _clean_cell(v) -> str:
    """Valeur de cellule conservée telle quelle : 0 reste « 0 », None (cellule vide/fusionnée) devient « »,
    un retour à la ligne interne devient une espace pour garder une ligne de tableau par ligne de texte."""
    return '' if v is None else ' '.join(str(v).split())


def classify_images(texts, images) -> None:
    """Ajoute image_role (technical / decorative / unknown) et image_role_source à chaque image.

    - Légende de figure adjacente → technical.
    - Sans légende → decorative SEULEMENT si le document légende ses autres figures ET si la
      page de l'image ne contient aucun titre de section numéroté ni légende (page de titre,
      couverture, intercalaire). Le numéro de page n'est jamais utilisé.
    - Sinon → unknown : l'image reste éligible à la recherche visuelle.
    """
    captioned_doc = any(i.get('figure_id') for i in images)
    page_text = {t['page']: t['text'] for t in texts}
    for im in images:
        text = page_text.get(im['page'], '')
        if im.get('figure_id'):
            im['image_role'], im['image_role_source'] = 'technical', f"{IMAGE_ROLE_RULE}:caption {im['figure_id']}"
        elif captioned_doc and not SECTION_RE.search(text) and not any(
                CAPTION_RE.match(line) for line in text.splitlines()):
            im['image_role'] = 'decorative'
            im['image_role_source'] = (f'{IMAGE_ROLE_RULE}:sans légende, document à figures légendées, '
                                       f'page sans section numérotée')
        else:
            im['image_role'], im['image_role_source'] = 'unknown', f'{IMAGE_ROLE_RULE}:aucun indice fiable'


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def find_figure_id(page, rect) -> str | None:
    """Identifiant de figure lu dans une légende adjacente ; None si absent ou ambigu."""
    found = set()
    for x0, y0, x1, y1, text, *_ in page.get_text('blocks'):
        m = CAPTION_RE.match(text)
        overlaps = x0 < rect.x1 and x1 > rect.x0
        near = 0 <= y0 - rect.y1 <= CAPTION_MAX_GAP or 0 <= rect.y0 - y1 <= CAPTION_MAX_GAP
        if m and overlaps and near:
            found.add(m.group(1).upper())
    return found.pop() if len(found) == 1 else None


def parse_pdf(data: bytes, source: str):
    """Extraction native (texte, tableaux, images), sans OCR : utilisée par l'application."""
    out = extract_pdf(data, source, ocr_mode='off')
    return out['texts'], out['tables'], out['images']


def _column_bands(page, table_boxes) -> list:
    """Bandes horizontales où le texte est en deux colonnes : [(y0, y1, x_gouttière)], [] si la page n'en a pas.

    Tout ce qui traverse l'axe médian (ligne de texte, tableau) et tout filet pleine largeur coupe la page en
    bandes. Une bande n'est en colonnes que si chaque côté porte au moins COLUMN_MIN_LINES lignes pleines hors
    tableau : étiquettes de marge, pages à une colonne et tableaux gardent l'extraction ordinaire.
    """
    width, height, mid = page.rect.width, page.rect.height, page.rect.width / 2
    lines = [pymupdf.Rect(ln['bbox']) for b in page.get_text('dict', flags=pymupdf.TEXTFLAGS_TEXT)['blocks']
             for ln in b.get('lines', ()) if abs(ln['dir'][0]) > 0.99 and any(s['text'].strip() for s in ln['spans'])]
    left = [r for r in lines if r.x1 <= mid + COLUMN_TOLERANCE]
    right = [r for r in lines if r.x0 >= mid - COLUMN_TOLERANCE and r.x1 > mid + COLUMN_TOLERANCE]
    boxes = [pymupdf.Rect(b) for b in table_boxes]

    def full(rects):
        return [r for r in rects if r.width >= COLUMN_LINE_RATIO * width and not any(r in b for b in boxes)]
    if min(len(full(left)), len(full(right))) < COLUMN_MIN_LINES:
        return []
    cuts = [(r.y0, r.y1) for r in lines + boxes
            if r.x0 < mid - COLUMN_TOLERANCE and r.x1 > mid + COLUMN_TOLERANCE]
    cuts += [(r.y0, r.y1) for r in (d['rect'] for d in page.get_drawings())
             if r.width >= RULE_RATIO * width and r.height <= COLUMN_TOLERANCE]
    bands, y = [], 0.0
    for y0, y1 in sorted(cuts) + [(height, height)]:
        if y0 > y:
            def inside(rects):
                return [r for r in rects if y <= (r.y0 + r.y1) / 2 < y0]
            lf, rt = inside(left), inside(right)
            if min(len(full(lf)), len(full(rt))) >= COLUMN_MIN_LINES:
                bands.append((y, y0, (max(r.x1 for r in lf) + min(r.x0 for r in rt)) / 2))
        y = max(y, y1)
    return bands


def page_text(page, table_boxes=()) -> tuple:
    """Texte natif dans l'ordre de lecture : (texte, mise en page 'single' | 'two_column').

    Ordinaire : get_text('text', sort=True), inchangé. Dans une bande à deux colonnes : colonne gauche puis droite,
    chacune triée de la même façon (les lignes d'un tableau contenu dans une colonne restent alignées). Garde-fou :
    les caractères doivent être exactement les mêmes que dans l'extraction ordinaire, sinon celle-ci est gardée.
    """
    plain = page.get_text('text', sort=True).strip()
    bands = _column_bands(page, table_boxes)
    if not bands:
        return plain, 'single'
    width, height, parts, y = page.rect.width, page.rect.height, [], 0.0
    clips = []
    for y0, y1, gutter in bands:
        clips += [(0, y, width, y0), (0, y0, gutter, y1), (gutter, y0, width, y1)]
        y = y1
    clips.append((0, y, width, height))
    for clip in clips:
        if clip[3] > clip[1]:
            parts.append(page.get_text('text', sort=True, clip=pymupdf.Rect(clip)).strip('\n'))
    text = '\n'.join(p for p in parts if p.strip()).strip()
    if Counter(''.join(text.split())) != Counter(''.join(plain.split())):
        return plain, 'single'
    return text, 'two_column'


def extract_pdf(data: bytes, source: str, ocr_mode: str = 'off'):
    """Extraction avec état par page : native, ocr, blank, needs_ocr (mode off), ocr_unavailable, ocr_no_text.

    Mode auto : l'OCR n'est lancé que sur une page sans texte natif significatif (aucun caractère
    alphanumérique) et non vide ; jamais sur une page de texte ordinaire, donc pas de doublon natif/OCR.
    Une page avec un peu de texte natif ET une zone scannée reste en natif (limite : travail ultérieur).
    """
    if ocr_mode not in OCR_MODES:
        raise ValueError(f'Mode OCR inconnu : {ocr_mode} (attendu : {OCR_MODES}).')
    status = ocr_status() if ocr_mode == 'auto' else None
    doc = pymupdf.open(stream=data, filetype='pdf')
    digest = sha256(data)[:12]
    texts, tables, images, pages = [], [], [], []
    for page_index, page in enumerate(doc):
        p = page_index + 1
        try:
            found_tables = page.find_tables().tables
        except Exception:
            found_tables = []   # Certains PDF ne se prêtent pas au détecteur de tableaux.
        text, layout = page_text(page, [t.bbox for t in found_tables])
        info = {'page': p, 'extraction_method': 'native'}
        if not MEANINGFUL_TEXT_RE.search(text):
            text = ''
            if not page.get_images() and not page.get_drawings() and _looks_blank(page):
                info['extraction_method'] = 'blank'      # page réellement vide : rien à indexer
            elif ocr_mode == 'off':
                info['extraction_method'] = 'needs_ocr'
            elif not status['available']:
                info['extraction_method'] = 'ocr_unavailable'
            else:
                text = _ocr_page(page, status)
                if MEANINGFUL_TEXT_RE.search(text):
                    info.update(extraction_method='ocr', ocr_language=status['language'], ocr_dpi=OCR_DPI)
                else:
                    text = ''
                    info['extraction_method'] = 'blank' if _looks_blank(page) else 'ocr_no_text'
        pages.append({**info, 'text_layout': layout})
        if text:
            texts.append({'id': f'P{p:02d}-TEXT', 'page': p, 'type': 'texte', 'text': text,
                          'document': source, 'sha': digest, **{k: v for k, v in info.items() if k != 'page'}})
        # Pas de détection de tableaux sur une page OCR : la structure d'un tableau scanné n'est pas garantie.
        if info['extraction_method'] == 'native':
            try:
                for j, table in enumerate(found_tables, 1):
                    clean = [[_clean_cell(v) for v in row] for row in table.extract()]
                    if not clean:
                        continue
                    internal_header = not table.header.external   # en-tête = 1re ligne extraite (PyMuPDF)
                    tables.append({'id': f'P{p:02d}-TAB{j:02d}', 'page': p, 'type': 'tableau',
                                   'text': '\n'.join(' | '.join(r) for r in clean), 'rows': clean,
                                   'header': clean[0] if internal_header else None,
                                   'data_rows': clean[1:] if internal_header else clean,
                                   'extraction_method': 'native', 'document': source, 'sha': digest})
            except Exception:
                pass  # Certains PDF ne se prêtent pas au détecteur de tableaux.
        seen = set()
        for j, info in enumerate(page.get_images(full=True), 1):
            xref = info[0]
            if xref in seen:
                continue
            seen.add(xref)
            try:
                item = doc.extract_image(xref)
                im = Image.open(io.BytesIO(item['image'])).convert('RGB')
                if im.width < MIN_IMAGE_SIZE[0] or im.height < MIN_IMAGE_SIZE[1]:
                    continue
                buffer = io.BytesIO()
                im.save(buffer, format='PNG')
                img_bytes = buffer.getvalue()
                rects = page.get_image_rects(xref)
                images.append({'id': f'P{p:02d}-IMG{j:02d}', 'page': p, 'type': 'image',
                               'bytes': img_bytes, 'width': im.width, 'height': im.height,
                               'figure_id': find_figure_id(page, rects[0]) if len(rects) == 1 else None,
                               'document': source, 'sha': digest})
            except Exception:
                continue
    doc.close()
    classify_images(texts, images)
    return {'texts': texts, 'tables': tables, 'images': images, 'pages': pages,
            'ocr': {k: v for k, v in (status or {}).items() if k != 'setup'} | {'mode': ocr_mode},
            'ocr_setup': (status or {}).get('setup', '')}


def page_count(data: bytes) -> int:
    with pymupdf.open(stream=data, filetype='pdf') as doc:
        return len(doc)
