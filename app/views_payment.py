import uuid
import random
import json
from decimal import Decimal
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.utils import timezone
from django.http import JsonResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.contrib.auth.decorators import login_required
from app.decorators_admin import admin_required
from .models import Produk, Pesanan, ItemPesanan, TransaksiPaymentGateway
from .services_midtrans import (
    create_snap_transaction,
    check_transaction_status,
    verify_signature,
    get_midtrans_config
)


# ─────────────────────────────────────────────────────────────
#  HELPER KERANJANG (SESSION-BASED CART)
# ─────────────────────────────────────────────────────────────

def _get_cart(request):
    """Mengambil keranjang dari session request."""
    if 'cart' not in request.session:
        request.session['cart'] = {}
    return request.session['cart']


def _save_cart(request, cart):
    """Menyimpan keranjang ke session."""
    request.session['cart'] = cart
    request.session.modified = True


# ─────────────────────────────────────────────────────────────
#  KERANJANG BELANJA
# ─────────────────────────────────────────────────────────────

def tambah_keranjang(request, slug):
    """Menambahkan produk ke keranjang belanja."""
    produk = get_object_or_404(Produk, slug=slug, tersedia=True)
    cart = _get_cart(request)
    p_id = str(produk.id)

    jumlah_tambah = int(request.POST.get('jumlah', 1))
    if jumlah_tambah < 1:
        jumlah_tambah = 1

    if p_id in cart:
        cart[p_id]['jumlah'] += jumlah_tambah
    else:
        cart[p_id] = {
            'nama': produk.nama_produk,
            'slug': produk.slug,
            'harga': float(produk.harga),
            'jumlah': jumlah_tambah,
            'satuan': produk.satuan,
            'foto': produk.foto.url if produk.foto else '',
        }

    _save_cart(request, cart)
    messages.success(request, f'"{produk.nama_produk}" ({jumlah_tambah} {produk.satuan}) ditambahkan ke keranjang!')

    next_url = request.POST.get('next') or request.GET.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('lihat_keranjang')


def beli_sekarang(request, slug):
    """Fitur Beli Sekarang: langsung masukkan ke keranjang dan arahkan ke checkout."""
    produk = get_object_or_404(Produk, slug=slug, tersedia=True)
    cart = _get_cart(request)
    p_id = str(produk.id)

    # Tambahkan atau timpa 1 item
    if p_id in cart:
        cart[p_id]['jumlah'] += 1
    else:
        cart[p_id] = {
            'nama': produk.nama_produk,
            'slug': produk.slug,
            'harga': float(produk.harga),
            'jumlah': 1,
            'satuan': produk.satuan,
            'foto': produk.foto.url if produk.foto else '',
        }
    _save_cart(request, cart)
    return redirect('checkout')


def kurangi_keranjang(request, slug):
    """Mengurangi 1 jumlah item di keranjang."""
    produk = get_object_or_404(Produk, slug=slug)
    cart = _get_cart(request)
    p_id = str(produk.id)

    if p_id in cart:
        cart[p_id]['jumlah'] -= 1
        if cart[p_id]['jumlah'] <= 0:
            del cart[p_id]
        _save_cart(request, cart)

    return redirect('lihat_keranjang')


def hapus_keranjang(request, slug):
    """Menghapus produk dari keranjang."""
    produk = get_object_or_404(Produk, slug=slug)
    cart = _get_cart(request)
    p_id = str(produk.id)

    if p_id in cart:
        del cart[p_id]
        _save_cart(request, cart)
        messages.info(request, f'"{produk.nama_produk}" telah dihapus dari keranjang.')

    return redirect('lihat_keranjang')


def lihat_keranjang(request):
    """Halaman tampilan daftar item di keranjang."""
    cart = _get_cart(request)
    cart_items = []
    total_harga = Decimal('0')

    for p_id, item in cart.items():
        subtotal = Decimal(str(item['harga'])) * int(item['jumlah'])
        total_harga += subtotal
        item_slug = item.get('slug', '')
        item_nama = item.get('nama', '')
        item_foto = item.get('foto', '')
        item_satuan = item.get('satuan', 'pcs')
        cart_items.append({
            'id': p_id,
            'nama': item_nama,
            'slug': item_slug,
            'harga': Decimal(str(item['harga'])),
            'jumlah': item['jumlah'],
            'satuan': item_satuan,
            'foto': item_foto,
            'subtotal': subtotal,
            'produk': {
                'nama_produk': item_nama,
                'slug': item_slug,
                'foto': {'url': item_foto} if item_foto else None,
                'satuan': item_satuan,
                'kategori': {'nama': item_satuan}
            }
        })

    # Ongkir gratis jika belanja > Rp 100.000
    ongkir = Decimal('0') if total_harga >= Decimal('100000') or total_harga == 0 else Decimal('10000')
    grand_total = total_harga + ongkir

    context = {
        'title': 'Keranjang Belanja - Lesaffrone Bakery',
        'heading': 'Keranjang Belanja Anda',
        'cart_items': cart_items,
        'total_harga': total_harga,
        'ongkir': ongkir,
        'grand_total': grand_total,
        'is_empty': len(cart_items) == 0,
    }
    return render(request, 'pembayaran/keranjang.html', context)


# ─────────────────────────────────────────────────────────────
#  CHECKOUT PESANAN
# ─────────────────────────────────────────────────────────────

def checkout_view(request):
    """Halaman checkout dan formulir data pengiriman."""
    cart = _get_cart(request)
    if not cart:
        messages.warning(request, 'Keranjang belanja Anda masih kosong. Silakan pilih produk terlebih dahulu.')
        return redirect('katalog')

    cart_items = []
    total_harga = Decimal('0')

    for p_id, item in cart.items():
        subtotal = Decimal(str(item['harga'])) * int(item['jumlah'])
        total_harga += subtotal
        item_slug = item.get('slug', '')
        item_nama = item.get('nama', '')
        item_foto = item.get('foto', '')
        item_satuan = item.get('satuan', 'pcs')
        cart_items.append({
            'id': p_id,
            'nama': item_nama,
            'slug': item_slug,
            'harga': Decimal(str(item['harga'])),
            'jumlah': item['jumlah'],
            'satuan': item_satuan,
            'foto': item_foto,
            'subtotal': subtotal,
            'produk': {
                'nama_produk': item_nama,
                'slug': item_slug,
                'foto': {'url': item_foto} if item_foto else None,
                'satuan': item_satuan,
                'kategori': {'nama': item_satuan}
            }
        })

    ongkir = Decimal('0') if total_harga >= Decimal('100000') else Decimal('10000')
    grand_total = total_harga + ongkir

    if request.method == 'POST':
        nama = request.POST.get('nama_pelanggan', '').strip()
        telepon = request.POST.get('telepon', '').strip()
        email = request.POST.get('email', '').strip()
        alamat = request.POST.get('alamat_pengiriman', '').strip()
        catatan = request.POST.get('catatan', '').strip()
        metode = request.POST.get('metode_pembayaran', 'qris')

        is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax') == '1'

        if not nama or not telepon or not alamat:
            if is_ajax:
                return JsonResponse({'success': False, 'error': 'Harap lengkapi nama penerima, nomor telepon/WhatsApp, dan alamat pengiriman.'}, status=400)
            messages.error(request, 'Harap lengkapi nama penerima, nomor telepon/WhatsApp, dan alamat pengiriman.')
        else:
            # Generate invoice number
            now_str = timezone.now().strftime('%Y%m%d')
            rand_code = ''.join(random.choices('ABCDEFGHJKLMNPQRSTUVWXYZ23456789', k=4))
            nomor_pesanan = f"ORD-{now_str}-{rand_code}"

            pesanan = Pesanan.objects.create(
                nomor_pesanan=nomor_pesanan,
                user=request.user if request.user.is_authenticated else None,
                nama_pelanggan=nama,
                email=email,
                telepon=telepon,
                alamat_pengiriman=alamat,
                catatan=catatan,
                total_harga=total_harga,
                ongkir=ongkir,
                grand_total=grand_total,
                status='menunggu_pembayaran',
                metode_pembayaran=metode,
            )

            # Buat ItemPesanan
            for item in cart_items:
                prod = Produk.objects.filter(slug=item['slug']).first()
                ItemPesanan.objects.create(
                    pesanan=pesanan,
                    produk=prod,
                    nama_produk=item['nama'],
                    harga_satuan=item['harga'],
                    jumlah=item['jumlah'],
                    subtotal=item['subtotal'],
                )

            # Inisialisasi Transaksi Midtrans Snap Payment Gateway
            finish_url = request.build_absolute_uri(reverse('payment_midtrans_finish', args=[pesanan.id]))
            snap_res = create_snap_transaction(pesanan, items=pesanan.items.all(), finish_url=finish_url, request=request)

            snap_token = ''
            redirect_url = ''
            status_msg = 'Menunggu pembayaran via Midtrans Snap'

            if snap_res.get('success'):
                snap_token = snap_res.get('token', '')
                redirect_url = snap_res.get('redirect_url', '')
            else:
                # Fallback jika offline/sandboxed
                snap_token = f"MIDTRANS-DEV-{nomor_pesanan}"
                redirect_url = f"/payment/midtrans/{pesanan.id}/"
                status_msg = f"Menunggu pembayaran ({snap_res.get('error', 'Midtrans')})"

            TransaksiPaymentGateway.objects.create(
                pesanan=pesanan,
                transaction_id=pesanan.nomor_pesanan,
                merchant_id='LESAFFRONE-MIDTRANS',
                payment_type='midtrans_snap',
                bank=metode,
                va_number=snap_token,
                qr_string=redirect_url,
                status_transaksi='pending',
                status_code='201',
                status_message=status_msg,
                expired_at=timezone.now() + timezone.timedelta(hours=24),
            )

            # Kosongkan keranjang setelah order dibuat
            request.session['cart'] = {}
            request.session.modified = True

            if is_ajax:
                return JsonResponse({
                    'success': snap_res.get('success', False),
                    'snap_token': snap_token,
                    'redirect_url': redirect_url,
                    'order_id': str(pesanan.id),
                    'nomor_pesanan': pesanan.nomor_pesanan,
                    'finish_url': finish_url,
                    'error_detail': str(snap_res.get('error', '')) if not snap_res.get('success') else '',
                })

            return redirect('payment_midtrans', order_id=pesanan.id)

    # Pre-fill user data jika sudah login
    initial_nama = ''
    initial_telp = ''
    initial_email = ''
    initial_alamat = ''
    if request.user.is_authenticated:
        initial_nama = request.user.first_name or request.user.username
        initial_email = request.user.email
        if hasattr(request.user, 'anggota'):
            initial_telp = request.user.anggota.telp or ''
            initial_alamat = request.user.anggota.alamat or ''

    cfg = get_midtrans_config(request)

    context = {
        'title': 'Checkout Pemesanan - Lesaffrone Bakery',
        'heading': 'Formulir Checkout & Pengiriman',
        'cart_items': cart_items,
        'total_harga': total_harga,
        'ongkir': ongkir,
        'grand_total': grand_total,
        'initial_nama': initial_nama,
        'initial_telp': initial_telp,
        'initial_email': initial_email,
        'initial_alamat': initial_alamat,
        'snap_js': cfg['snap_js'],
        'client_key': cfg['client_key'],
    }
    return render(request, 'pembayaran/checkout.html', context)


# ─────────────────────────────────────────────────────────────
#  MIDTRANS PAYMENT GATEWAY (SNAP INTEGRATION)
# ─────────────────────────────────────────────────────────────

def payment_midtrans_view(request, order_id):
    """
    Antarmuka pembayaran resmi terintegrasi Midtrans Snap.
    Mendukung popup Snap (snap.pay) dan redirect langsung.
    """
    pesanan = get_object_or_404(Pesanan, id=order_id)
    gateway = get_object_or_404(TransaksiPaymentGateway, pesanan=pesanan)

    # Jika sudah dibayar, langsung bawa ke invoice
    if pesanan.status == 'dibayar' or gateway.status_transaksi == 'settlement':
        messages.info(request, 'Pesanan ini sudah berhasil dibayar!')
        return redirect('order_invoice', order_id=pesanan.id)

    # Izinkan update Server Key langsung dari form developer / user
    if request.method == 'POST' and 'update_midtrans_key' in request.POST:
        new_key = request.POST.get('server_key', '').strip()
        new_client = request.POST.get('client_key', '').strip()
        if new_key:
            from django.conf import settings
            settings.MIDTRANS_SERVER_KEY = new_key
            request.session['MIDTRANS_SERVER_KEY'] = new_key
            if new_client:
                settings.MIDTRANS_CLIENT_KEY = new_client
                request.session['MIDTRANS_CLIENT_KEY'] = new_client

            finish_url = request.build_absolute_uri(reverse('payment_midtrans_finish', args=[pesanan.id]))
            snap_res = create_snap_transaction(pesanan, items=pesanan.items.all(), finish_url=finish_url, request=request)
            if snap_res.get('success'):
                gateway.snap_token = snap_res.get('token', '')
                gateway.redirect_url = snap_res.get('redirect_url', '')
                gateway.status_message = 'Token diperbarui dengan Server Key baru'
                gateway.save()
                messages.success(request, '✅ Kunci Midtrans berhasil diterapkan! Token Snap baru berhasil digenerate.')
            else:
                messages.warning(request, f'Kunci disimpan, tetapi Midtrans merespons: {snap_res.get("error")}')
            return redirect('payment_midtrans', order_id=pesanan.id)

    cfg = get_midtrans_config(request)

    # Jika snap_token belum valid atau masih dummy dev, coba generate token asli
    if not gateway.snap_token or gateway.snap_token.startswith('MIDTRANS-DEV-'):
        finish_url = request.build_absolute_uri(reverse('payment_midtrans_finish', args=[pesanan.id]))
        snap_res = create_snap_transaction(pesanan, items=pesanan.items.all(), finish_url=finish_url, request=request)
        if snap_res.get('success'):
            gateway.snap_token = snap_res.get('token', '')
            gateway.redirect_url = snap_res.get('redirect_url', '')
            gateway.save()

    context = {
        'title': f'Pembayaran Midtrans - {pesanan.nomor_pesanan}',
        'pesanan': pesanan,
        'gateway': gateway,
        'items': pesanan.items.all(),
        'snap_token': gateway.snap_token,
        'redirect_url': gateway.redirect_url,
        'snap_js': cfg['snap_js'],
        'client_key': cfg['client_key'],
        'server_key': cfg['server_key'],
        'is_sandbox': cfg['is_sandbox'],
    }
    return render(request, 'pembayaran/sandbox_gateway.html', context)


def payment_sandbox_view(request, order_id):
    """Alias untuk backwards compatibility."""
    return payment_midtrans_view(request, order_id)


def payment_midtrans_finish(request, order_id):
    """
    Handler redirect finish setelah pelanggan menyelesaikan pembayaran di Midtrans Snap.
    """
    pesanan = get_object_or_404(Pesanan, id=order_id)
    gateway = TransaksiPaymentGateway.objects.filter(pesanan=pesanan).first()

    # Cek status langsung ke Midtrans API v2
    check_res = check_transaction_status(pesanan.nomor_pesanan)
    now = timezone.now()

    if check_res.get('success'):
        data = check_res['data']
        trx_status = data.get('transaction_status')
        fraud_status = data.get('fraud_status')

        if trx_status in ['settlement', 'capture']:
            if fraud_status == 'challenge':
                if gateway:
                    gateway.status_transaksi = 'pending'
                    gateway.status_message = 'Pembayaran dalam verifikasi anti-fraud (Challenge)'
                    gateway.save()
            else:
                if gateway:
                    gateway.status_transaksi = 'settlement'
                    gateway.status_code = data.get('status_code', '200')
                    gateway.status_message = 'Pembayaran Midtrans berhasil diverifikasi (Settlement)'
                    gateway.settled_at = now
                    gateway.save()

                if pesanan.status != 'dibayar':
                    pesanan.status = 'dibayar'
                    pesanan.waktu_bayar = now
                    pesanan.save()

                    # Kurangi stok produk secara otomatis
                    for item in pesanan.items.all():
                        if item.produk:
                            if item.produk.stok >= item.jumlah:
                                item.produk.stok -= item.jumlah
                            else:
                                item.produk.stok = 0
                            item.produk.save(update_fields=['stok'])

                messages.success(request, f'🎉 Pembayaran Berhasil! Pesanan #{pesanan.nomor_pesanan} telah lunas.')
                return redirect('order_invoice', order_id=pesanan.id)

        elif trx_status in ['deny', 'cancel', 'expire']:
            if gateway:
                gateway.status_transaksi = trx_status
                gateway.save()
            pesanan.status = 'dibatalkan'
            pesanan.save()
            messages.warning(request, f'Pembayaran pesanan #{pesanan.nomor_pesanan} {trx_status}.')
            return redirect('payment_midtrans', order_id=pesanan.id)

    # Fallback status param jika Midtrans redirect menyertakan transaction_status
    status_param = request.GET.get('transaction_status') or request.GET.get('status')
    if status_param in ['settlement', 'capture', 'success']:
        if gateway:
            gateway.status_transaksi = 'settlement'
            gateway.status_code = '200'
            gateway.status_message = 'Pembayaran Midtrans selesai diverifikasi'
            gateway.settled_at = now
            gateway.save()

        if pesanan.status != 'dibayar':
            pesanan.status = 'dibayar'
            pesanan.waktu_bayar = now
            pesanan.save()
            for item in pesanan.items.all():
                if item.produk:
                    if item.produk.stok >= item.jumlah:
                        item.produk.stok -= item.jumlah
                    else:
                        item.produk.stok = 0
                    item.produk.save(update_fields=['stok'])

        messages.success(request, f'🎉 Pembayaran Berhasil! Pesanan #{pesanan.nomor_pesanan} telah lunas.')
        return redirect('order_invoice', order_id=pesanan.id)

    messages.info(request, f'Status pembayaran pesanan #{pesanan.nomor_pesanan} sedang diproses.')
    return redirect('payment_midtrans', order_id=pesanan.id)


def payment_midtrans_check_status(request, order_id):
    """
    Endpoint AJAX untuk memeriksa status pembayaran real-time ke Midtrans API.
    """
    pesanan = get_object_or_404(Pesanan, id=order_id)
    gateway = TransaksiPaymentGateway.objects.filter(pesanan=pesanan).first()

    check_res = check_transaction_status(pesanan.nomor_pesanan)
    now = timezone.now()

    if check_res.get('success'):
        data = check_res['data']
        trx_status = data.get('transaction_status')

        if trx_status in ['settlement', 'capture']:
            if gateway:
                gateway.status_transaksi = 'settlement'
                gateway.status_code = data.get('status_code', '200')
                gateway.status_message = 'Pembayaran Midtrans diverifikasi berhasil'
                gateway.settled_at = now
                gateway.save()

            if pesanan.status != 'dibayar':
                pesanan.status = 'dibayar'
                pesanan.waktu_bayar = now
                pesanan.save()
                for item in pesanan.items.all():
                    if item.produk:
                        if item.produk.stok >= item.jumlah:
                            item.produk.stok -= item.jumlah
                        else:
                            item.produk.stok = 0
                        item.produk.save(update_fields=['stok'])

            return JsonResponse({
                'status': 'settlement',
                'message': 'Pembayaran Berhasil Diverifikasi!',
                'redirect': reverse('order_invoice', args=[pesanan.id])
            })
        else:
            return JsonResponse({
                'status': trx_status or 'pending',
                'message': f'Status saat ini: {trx_status or "Menunggu Pembayaran"}'
            })

    return JsonResponse({
        'status': 'pending',
        'message': 'Belum ada data pembayaran baru dari Midtrans.'
    })


@csrf_exempt
def midtrans_notification_webhook(request):
    """
    Webhook handler resmi untuk menerima HTTP POST notification dari Midtrans Server.
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    try:
        data = json.loads(request.body.decode('utf-8'))
    except Exception:
        return JsonResponse({'error': 'Invalid JSON format'}, status=400)

    order_id = data.get('order_id')
    status_code = data.get('status_code')
    gross_amount = data.get('gross_amount')
    signature_key = data.get('signature_key')
    transaction_status = data.get('transaction_status')
    fraud_status = data.get('fraud_status')

    if not verify_signature(order_id, status_code, gross_amount, signature_key):
        return JsonResponse({'error': 'Invalid signature key'}, status=403)

    pesanan = Pesanan.objects.filter(nomor_pesanan=order_id).first()
    if not pesanan:
        return JsonResponse({'error': 'Order not found'}, status=404)

    gateway = TransaksiPaymentGateway.objects.filter(pesanan=pesanan).first()
    now = timezone.now()

    if transaction_status in ['capture', 'settlement']:
        if fraud_status == 'challenge':
            if gateway:
                gateway.status_transaksi = 'pending'
                gateway.save()
        else:
            if gateway:
                gateway.status_transaksi = 'settlement'
                gateway.settled_at = now
                gateway.status_code = status_code
                gateway.status_message = f'Midtrans Webhook: {transaction_status}'
                gateway.save()

            if pesanan.status != 'dibayar':
                pesanan.status = 'dibayar'
                pesanan.waktu_bayar = now
                pesanan.save()
                for item in pesanan.items.all():
                    if item.produk:
                        if item.produk.stok >= item.jumlah:
                            item.produk.stok -= item.jumlah
                        else:
                            item.produk.stok = 0
                        item.produk.save(update_fields=['stok'])

    elif transaction_status in ['cancel', 'deny', 'expire']:
        if gateway:
            gateway.status_transaksi = transaction_status
            gateway.save()
        pesanan.status = 'dibatalkan'
        pesanan.save()

    elif transaction_status == 'pending':
        if gateway:
            gateway.status_transaksi = 'pending'
            gateway.save()

    return JsonResponse({'status': 'OK'})


def payment_simulate_action(request, order_id, action):
    """
    Aksi simulasi pembayaran (opsional/pengujian developer).
    """
    pesanan = get_object_or_404(Pesanan, id=order_id)
    gateway = get_object_or_404(TransaksiPaymentGateway, pesanan=pesanan)

    now = timezone.now()

    if action in ['success', 'settlement']:
        gateway.status_transaksi = 'settlement'
        gateway.status_code = '200'
        gateway.status_message = 'Pembayaran berhasil diverifikasi (Simulasi Midtrans)'
        gateway.settled_at = now
        gateway.save()

        pesanan.status = 'dibayar'
        pesanan.waktu_bayar = now
        pesanan.save()

        # Kurangi stok produk secara otomatis
        for item in pesanan.items.all():
            if item.produk:
                if item.produk.stok >= item.jumlah:
                    item.produk.stok -= item.jumlah
                else:
                    item.produk.stok = 0
                item.produk.save(update_fields=['stok'])

        messages.success(request, f'🎉 Pembayaran Berhasil! Pesanan {pesanan.nomor_pesanan} telah lunas.')
        return redirect('order_invoice', order_id=pesanan.id)

    elif action in ['deny', 'failed']:
        gateway.status_transaksi = 'deny'
        gateway.status_code = '202'
        gateway.status_message = 'Pembayaran ditolak / gagal'
        gateway.save()

        pesanan.status = 'dibatalkan'
        pesanan.save()
        messages.error(request, '⚠️ Pembayaran Ditolak / Gagal.')
        return redirect('payment_midtrans', order_id=pesanan.id)

    elif action == 'expire':
        gateway.status_transaksi = 'expire'
        gateway.status_code = '408'
        gateway.status_message = 'Waktu pembayaran telah kadaluarsa'
        gateway.expired_at = now
        gateway.save()

        pesanan.status = 'dibatalkan'
        pesanan.save()
        messages.warning(request, '⏳ Pembayaran telah kadaluarsa (Expired).')
        return redirect('payment_midtrans', order_id=pesanan.id)

    elif action == 'cancel':
        gateway.status_transaksi = 'cancel'
        gateway.status_code = '200'
        gateway.status_message = 'Pembayaran dibatalkan oleh pengguna'
        gateway.save()

        pesanan.status = 'dibatalkan'
        pesanan.save()
        messages.info(request, 'Transaksi pembayaran dibatalkan.')
        return redirect('katalog')

    return redirect('payment_midtrans', order_id=pesanan.id)


# ─────────────────────────────────────────────────────────────
#  INVOICE / BUKTI PEMBAYARAN RESMI
# ─────────────────────────────────────────────────────────────

def order_invoice_view(request, order_id):
    """Halaman Invoice resmi pesanan yang siap dicetak/diunduh."""
    pesanan = get_object_or_404(Pesanan, id=order_id)
    gateway = getattr(pesanan, 'transaksi_gateway', None)

    context = {
        'title': f'Invoice {pesanan.nomor_pesanan} - Lesaffrone Bakery',
        'pesanan': pesanan,
        'gateway': gateway,
        'items': pesanan.items.all(),
    }
    return render(request, 'pembayaran/invoice.html', context)


# ─────────────────────────────────────────────────────────────
#  RIWAYAT PESANAN (CUSTOMER & ADMIN)
# ─────────────────────────────────────────────────────────────

@login_required
def riwayat_pesanan_view(request):
    """Daftar riwayat pesanan milik pelanggan yang sedang login."""
    pesanan_list = Pesanan.objects.filter(user=request.user).order_by('-waktu_pesan')
    context = {
        'title': 'Riwayat Pesanan Saya - Lesaffrone Bakery',
        'heading': 'Riwayat Pesanan Anda',
        'pesanan_list': pesanan_list,
    }
    return render(request, 'pembayaran/riwayat_pesanan.html', context)


@admin_required
def admin_daftar_pesanan(request):
    """Panel Admin untuk memantau semua pesanan dan transaksi payment gateway."""
    status_filter = request.GET.get('status', '')
    pesanan_list = Pesanan.objects.select_related('user').prefetch_related('items', 'transaksi_gateway').all()

    if status_filter:
        pesanan_list = pesanan_list.filter(status=status_filter)

    total_semua = Pesanan.objects.count()
    total_dibayar = Pesanan.objects.filter(status='dibayar').count()
    total_menunggu = Pesanan.objects.filter(status='menunggu_pembayaran').count()

    context = {
        'title': 'Kelola Pesanan & Gateway - Admin Lesaffrone',
        'heading': 'Manajemen Pesanan & Transaksi Gateway',
        'pesanan_list': pesanan_list,
        'status_filter': status_filter,
        'total_semua': total_semua,
        'total_dibayar': total_dibayar,
        'total_menunggu': total_menunggu,
    }
    return render(request, 'admin_super/katalog/daftar_pesanan.html', context)


@admin_required
def admin_update_status_pesanan(request, order_id):
    """Admin mengubah status pengiriman pesanan (misal: diproses, dikirim, selesai)."""
    pesanan = get_object_or_404(Pesanan, id=order_id)
    if request.method == 'POST':
        new_status = request.POST.get('status')
        if new_status in dict(Pesanan.STATUS_CHOICES):
            pesanan.status = new_status
            pesanan.save(update_fields=['status'])
            messages.success(request, f'Status pesanan {pesanan.nomor_pesanan} diubah menjadi "{pesanan.get_status_display()}".')
    return redirect('app:admin_pesanan')

