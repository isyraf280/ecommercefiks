import os
import json
import base64
import hashlib
import urllib.request
import urllib.error
from django.conf import settings


def get_midtrans_config(request=None):
    """Mengambil konfigurasi Midtrans dari settings / environment."""
    server_key = getattr(settings, 'MIDTRANS_SERVER_KEY', '') or os.environ.get('MIDTRANS_SERVER_KEY', '')
    client_key = getattr(settings, 'MIDTRANS_CLIENT_KEY', '') or os.environ.get('MIDTRANS_CLIENT_KEY', '')

    # Bersihkan sisa session lama di browser jika pernah tersimpan
    if request and hasattr(request, 'session'):
        if 'MIDTRANS_SERVER_KEY' in request.session:
            try:
                del request.session['MIDTRANS_SERVER_KEY']
                request.session.modified = True
            except Exception:
                pass
        if 'MIDTRANS_CLIENT_KEY' in request.session:
            try:
                del request.session['MIDTRANS_CLIENT_KEY']
                request.session.modified = True
            except Exception:
                pass
    
    # Mode Sandbox diutamakan untuk pengujian
    is_sandbox = getattr(settings, 'MIDTRANS_FORCE_SANDBOX', True) or server_key.startswith('SB-')
    
    if is_sandbox:
        snap_url = 'https://app.sandbox.midtrans.com/snap/v1/transactions'
        snap_js = 'https://app.sandbox.midtrans.com/snap/snap.js'
        api_base = 'https://api.sandbox.midtrans.com/v2'
    else:
        snap_url = 'https://app.midtrans.com/snap/v1/transactions'
        snap_js = 'https://app.midtrans.com/snap/snap.js'
        api_base = 'https://api.midtrans.com/v2'

    return {
        'server_key': server_key,
        'client_key': client_key,
        'is_sandbox': is_sandbox,
        'snap_url': snap_url,
        'snap_js': snap_js,
        'api_base': api_base,
    }


def get_auth_header(server_key):
    """Menghasilkan HTTP Basic Authorization header untuk Midtrans."""
    raw = f"{server_key}:"
    encoded = base64.b64encode(raw.encode('utf-8')).decode('utf-8')
    return f"Basic {encoded}"


def create_snap_transaction(pesanan, items=None, finish_url=None, request=None):
    """
    Membuat transaksi Snap token & redirect URL ke Midtrans API.
    Menggunakan standard library urllib tanpa dependency eksternal.
    """
    cfg = get_midtrans_config(request)
    server_key = cfg['server_key']
    
    # 1. Rincian item
    item_details = []
    if items:
        for item in items:
            item_details.append({
                'id': str(item.id)[:45],
                'price': int(item.harga_satuan),
                'quantity': int(item.jumlah),
                'name': (item.nama_produk or 'Produk')[:50],
            })
    elif hasattr(pesanan, 'items'):
        for item in pesanan.items.all():
            item_details.append({
                'id': str(item.id)[:45],
                'price': int(item.harga_satuan),
                'quantity': int(item.jumlah),
                'name': (item.nama_produk or 'Produk')[:50],
            })

    # Tambahkan ongkir jika ada
    if pesanan.ongkir and pesanan.ongkir > 0:
        item_details.append({
            'id': 'SHIPPING-FEE',
            'price': int(pesanan.ongkir),
            'quantity': 1,
            'name': 'Ongkos Kirim Bakery',
        })

    # Hitung total item_details agar presisi sama dengan grand_total
    total_calculated = sum(i['price'] * i['quantity'] for i in item_details) if item_details else int(pesanan.grand_total)
    gross_amount = total_calculated if total_calculated > 0 else int(pesanan.grand_total)

    # 2. Data Pelanggan
    nama_depan = pesanan.nama_pelanggan.split()[0] if pesanan.nama_pelanggan else 'Pelanggan'
    nama_belakang = ' '.join(pesanan.nama_pelanggan.split()[1:]) if pesanan.nama_pelanggan and len(pesanan.nama_pelanggan.split()) > 1 else ''

    customer_details = {
        'first_name': nama_depan,
        'last_name': nama_belakang,
        'email': pesanan.email or 'customer@lesaffrone.com',
        'phone': pesanan.telepon or '08123456789',
        'shipping_address': {
            'first_name': nama_depan,
            'last_name': nama_belakang,
            'email': pesanan.email or 'customer@lesaffrone.com',
            'phone': pesanan.telepon or '08123456789',
            'address': (pesanan.alamat_pengiriman or 'Alamat Pelanggan')[:190],
        }
    }

    # 3. Payload Snap
    payload = {
        'transaction_details': {
            'order_id': pesanan.nomor_pesanan,
            'gross_amount': gross_amount,
        },
        'customer_details': customer_details,
    }

    if item_details:
        payload['item_details'] = item_details

    # Opsi filter kanal jika pelanggan memilih metode spesifik di formulir
    metode = getattr(pesanan, 'metode_pembayaran', 'midtrans_snap')
    if metode == 'qris':
        payload['enabled_payments'] = ['qris', 'gopay', 'shopeepay']
    elif metode == 'va_bca':
        payload['enabled_payments'] = ['bca_va']
    elif metode == 'va_mandiri':
        payload['enabled_payments'] = ['echannel']
    elif metode == 'va_bri':
        payload['enabled_payments'] = ['bri_va']
    elif metode == 'kartu_kredit':
        payload['enabled_payments'] = ['credit_card']

    if finish_url:
        payload['callbacks'] = {
            'finish': finish_url,
        }

    # 4. Kirim request ke Midtrans Snap API
    headers = {
        'Accept': 'application/json',
        'Content-Type': 'application/json',
        'Authorization': get_auth_header(server_key),
    }

    data_bytes = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(cfg['snap_url'], data=data_bytes, headers=headers)

    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            body = resp.read().decode('utf-8')
            res_json = json.loads(body)
            return {
                'success': True,
                'token': res_json.get('token'),
                'redirect_url': res_json.get('redirect_url'),
                'is_sandbox': cfg['is_sandbox'],
                'snap_js': cfg['snap_js'],
                'raw': res_json,
            }
    except urllib.error.HTTPError as e:
        err_body = e.read().decode('utf-8')
        try:
            err_json = json.loads(err_body)
        except Exception:
            err_json = {'error_message': err_body}
        return {
            'success': False,
            'status_code': e.code,
            'error': err_json,
            'is_sandbox': cfg['is_sandbox'],
            'snap_js': cfg['snap_js'],
        }
    except Exception as e:
        return {
            'success': False,
            'error': str(e),
            'is_sandbox': cfg['is_sandbox'],
            'snap_js': cfg['snap_js'],
        }


def check_transaction_status(order_id):
    """
    Mengecek status transaksi langsung ke Midtrans API v2.
    GET https://api.midtrans.com/v2/{order_id}/status
    """
    cfg = get_midtrans_config()
    server_key = cfg['server_key']
    url = f"{cfg['api_base']}/{order_id}/status"

    headers = {
        'Accept': 'application/json',
        'Authorization': get_auth_header(server_key),
    }

    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode('utf-8')
            return {
                'success': True,
                'data': json.loads(body)
            }
    except urllib.error.HTTPError as e:
        err_body = e.read().decode('utf-8')
        try:
            err_json = json.loads(err_body)
        except Exception:
            err_json = {'error_message': err_body}
        return {
            'success': False,
            'status_code': e.code,
            'error': err_json
        }
    except Exception as e:
        return {
            'success': False,
            'error': str(e)
        }


def verify_signature(order_id, status_code, gross_amount, signature_key):
    """
    Memvalidasi signature key dari webhook notifikasi Midtrans:
    SHA512(order_id + status_code + gross_amount + ServerKey)
    """
    cfg = get_midtrans_config()
    server_key = cfg['server_key']
    # gross_amount dari Midtrans biasanya berformat float string seperti "10000.00" atau "10000"
    raw_str = f"{order_id}{status_code}{gross_amount}{server_key}"
    computed = hashlib.sha512(raw_str.encode('utf-8')).hexdigest()
    return computed == signature_key

