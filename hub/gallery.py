"""Galería de variantes: lectura segura del zip, estructura producto/SKU/fotos, orden de fotos y conversión a WebP.

Sin dependencias de hub.app ni de la base de datos (se puede probar de forma aislada).

Estructura esperada del zip:  <Producto>/<SKU o SKU_color>/<fotos>
Política de orden de fotos (la misma que usaba el flujo de n8n):
  · «nombre_n.ext» → posición n.
  · Las fotos sin número van, alfabéticamente, antes de la de número más alto.
  · Si ninguna tiene número, todas van alfabéticas.
"""
import io, os, re, shutil, zipfile
from pathlib import PurePosixPath

from PIL import Image, ImageOps, UnidentifiedImageError

IMAGE_EXT = re.compile(r'\.(png|jpe?g|webp)$', re.I)
IGNORED_PARTS = {'__macosx', 'thumbs.db', 'desktop.ini'}
MAX_IMAGES_PER_PRODUCT = 100
WEBP_QUALITY = 82
Image.MAX_IMAGE_PIXELS = 100_000_000  # mismo límite que el conversor de n8n


class GalleryError(Exception):
    """Error de validación explicable al usuario."""


def _fix_name(info):
    """Los zips sin la marca UTF-8 guardan los nombres en cp437; muchos programas los escriben en UTF-8 igualmente."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        return name.encode('cp437').decode('utf-8')
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def extract_zip(zip_path, dest, max_files=3000, max_total=3 * 1024 ** 3, max_file=100 * 1024 ** 2):
    """Extrae solo las imágenes del zip a `dest`, conservando la ruta relativa.

    Protege contra rutas absolutas o con «..», zips con tamaños declarados falsos (se cuenta lo realmente
    escrito) y exceso de ficheros. Devuelve la lista de rutas ignoradas (no son imágenes o están ocultas).
    """
    dest = os.path.realpath(dest)
    os.makedirs(dest, exist_ok=True)
    ignored, written_total, count = [], 0, 0
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise GalleryError('El archivo no es un zip válido') from exc
    with archive:
        infos = archive.infolist()
        if len(infos) > max_files * 3:
            raise GalleryError(f'El zip tiene demasiadas entradas ({len(infos)})')
        for info in infos:
            if info.is_dir():
                continue
            name = _fix_name(info).replace('\\', '/')
            parts = [p for p in PurePosixPath(name).parts if p not in ('', '.')]
            if not parts or name.startswith('/') or any(p == '..' for p in parts) or re.match(r'^[A-Za-z]:', parts[0]):
                raise GalleryError(f'Ruta no permitida dentro del zip: {name[:120]}')
            if any(p.startswith('.') or p.lower() in IGNORED_PARTS for p in parts) or not IMAGE_EXT.search(parts[-1]):
                ignored.append(name)
                continue
            if info.flag_bits & 0x1:
                raise GalleryError('El zip está cifrado con contraseña')
            count += 1
            if count > max_files:
                raise GalleryError(f'Más de {max_files} imágenes en el zip')
            target = os.path.realpath(os.path.join(dest, *parts))
            if os.path.commonpath([dest, target]) != dest:
                raise GalleryError(f'Ruta no permitida dentro del zip: {name[:120]}')
            os.makedirs(os.path.dirname(target), exist_ok=True)
            size = 0
            with archive.open(info) as src, open(target, 'wb') as out:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    written_total += len(chunk)
                    if size > max_file:
                        raise GalleryError(f'{parts[-1]} supera {max_file // 1024 ** 2} MB')
                    if written_total > max_total:
                        raise GalleryError('El contenido descomprimido es demasiado grande')
                    out.write(chunk)
    return ignored


def sku_candidates(folder_name):
    """SKU posibles de una carpeta: el nombre completo y lo anterior al primer «_» (SKU_color). En mayúsculas."""
    name = folder_name.strip().upper()
    prefix = name.split('_')[0].strip()
    return list(dict.fromkeys(c for c in (name, prefix) if c))


def _collate_key(name):
    return [int(t) if t.isdigit() else t.casefold() for t in re.split(r'(\d+)', name)]


def order_files(folder_name, files):
    """Ordena los nombres de fichero según la política; lanza GalleryError si hay números repetidos."""
    numbered, plain = [], []
    for f in files:
        stem = re.sub(r'\.[^.]+$', '', f)
        m = re.search(r'_(\d+)$', stem)
        (numbered if m else plain).append((int(m.group(1)) if m else None, f))
    numbered.sort(key=lambda x: (x[0], _collate_key(x[1])))
    for a, b in zip(numbered, numbered[1:]):
        if a[0] == b[0]:
            raise GalleryError(f'Carpeta {folder_name}: dos fotos con el mismo número _{a[0]}: {a[1]} | {b[1]}')
    plain.sort(key=lambda x: _collate_key(x[1]))
    ordered = [f for _, f in numbered]
    if not numbered:
        return [f for _, f in plain]
    last = ordered.pop()
    return ordered + [f for _, f in plain] + [last]


def scan(root):
    """Recorre root/<Producto>/<SKU>/<fotos>. Cada producto se valida por separado: un error en uno no impide el resto.

    Devuelve (productos, avisos_generales). Producto = {name, errors, warnings, variants:[{folder, candidates, files}]}.
    """
    products, general = [], []
    if not os.path.isdir(root):
        raise GalleryError('No hay contenido que procesar')
    entries = sorted(os.listdir(root), key=_collate_key)
    # Un zip puede traer una carpeta envolvente (p. ej. el nombre del zip) con todos los productos dentro.
    loose = [e for e in entries if os.path.isfile(os.path.join(root, e))]
    if loose:
        general.append(f'{len(loose)} imagen(es) sueltas en la raíz del zip ignoradas (deben ir en Producto/SKU/)')
    for entry in entries:
        product_dir = os.path.join(root, entry)
        if not os.path.isdir(product_dir):
            continue
        product = {'name': entry, 'errors': [], 'warnings': [], 'variants': []}
        products.append(product)
        sub = sorted(os.listdir(product_dir), key=_collate_key)
        stray = [s for s in sub if os.path.isfile(os.path.join(product_dir, s))]
        if stray:
            product['warnings'].append(f'{len(stray)} imagen(es) fuera de una carpeta de SKU ignoradas')
        total = 0
        for folder in (s for s in sub if os.path.isdir(os.path.join(product_dir, s))):
            variant_dir = os.path.join(product_dir, folder)
            files = [f for f in os.listdir(variant_dir) if os.path.isfile(os.path.join(variant_dir, f)) and IMAGE_EXT.search(f)]
            nested = [d for d in os.listdir(variant_dir) if os.path.isdir(os.path.join(variant_dir, d))]
            if nested:
                product['warnings'].append(f'Carpeta {folder}: subcarpetas ignoradas ({", ".join(nested[:3])})')
            if not files:
                product['errors'].append(f'Carpeta {folder}: no contiene imágenes PNG, JPG o WebP')
                continue
            stems = [re.sub(r'\.[^.]+$', '', f).lower() for f in files]
            dup = sorted({s for s in stems if stems.count(s) > 1})
            if dup:
                product['errors'].append(f'Carpeta {folder}: nombres repetidos (misma foto en dos formatos): {" | ".join(dup)}')
                continue
            try:
                ordered = order_files(folder, files)
            except GalleryError as exc:
                product['errors'].append(str(exc))
                continue
            # Dos carpetas pueden compartir prefijo (AB123_V y AB123_R) y ser SKU distintos: el choque real
            # se detecta al resolver cada carpeta contra Shopify, no aquí.
            total += len(ordered)
            product['variants'].append({'folder': folder, 'candidates': sku_candidates(folder), 'files': ordered})
        if not product['variants'] and not product['errors']:
            product['errors'].append('No hay subcarpetas de SKU con imágenes')
        if total > MAX_IMAGES_PER_PRODUCT:
            product['errors'].append(f'{total} fotos superan el máximo de {MAX_IMAGES_PER_PRODUCT} por producto')
    if not products:
        raise GalleryError('El zip no contiene carpetas de producto con imágenes')
    return products, general


def validate_images(root, product):
    """Comprueba que cada foto se abre (no está corrupta). Devuelve la lista de errores."""
    errors = []
    for v in product['variants']:
        for f in v['files']:
            try:
                with Image.open(os.path.join(root, product['name'], v['folder'], f)) as im:
                    im.verify()
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
                errors.append(f'{v["folder"]}/{f}: imagen no válida ({type(exc).__name__})')
    return errors


def to_webp(path, quality=WEBP_QUALITY):
    """Convierte una imagen a WebP (las que ya son WebP pasan tal cual). Devuelve (bytes, nombre.webp)."""
    base = re.sub(r'\.[^.]+$', '', os.path.basename(path)) + '.webp'
    if path.lower().endswith('.webp'):
        with open(path, 'rb') as fh:
            return fh.read(), base
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode not in ('RGB', 'RGBA'):
            im = im.convert('RGBA' if 'A' in im.getbands() or im.mode == 'P' and 'transparency' in im.info else 'RGB')
        buf = io.BytesIO()
        im.save(buf, 'WEBP', quality=max(1, min(100, int(quality))), method=4)
    return buf.getvalue(), base


def remove_tree(path):
    shutil.rmtree(path, ignore_errors=True)
