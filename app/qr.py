"""QR code generation utilities."""

from __future__ import annotations

import io

import qrcode
import qrcode.image.svg


def config_to_qr_svg(config_text: str) -> str:
    """Generate an SVG QR code from a WireGuard config, returned as a string."""
    factory = qrcode.image.svg.SvgPathImage
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_L)
    qr.add_data(config_text)
    qr.make(fit=True)
    img = qr.make_image(image_factory=factory)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode("utf-8")
