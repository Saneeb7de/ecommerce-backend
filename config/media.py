import cloudinary
import cloudinary.uploader
from django.conf import settings
from PIL import Image, UnidentifiedImageError

MAX_IMAGE_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_IMAGE_PIXELS = 25_000_000           # Guard against decompression bombs
ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "GIF"}
ALLOWED_PUBLIC_ID_PREFIX = "ecommerce/"


class MediaValidationError(Exception):
    pass


class MediaConfigError(Exception):
    pass


class MediaUploadError(Exception):
    pass


def _configure_cloudinary():
    cloud_name = getattr(settings, "CLOUDINARY_CLOUD_NAME", "")
    api_key = getattr(settings, "CLOUDINARY_API_KEY", "")
    api_secret = getattr(settings, "CLOUDINARY_API_SECRET", "")
    if not (cloud_name and api_key and api_secret):
        raise MediaConfigError("Media storage credentials are not configured.")
    cloudinary.config(
        cloud_name=cloud_name,
        api_key=api_key,
        api_secret=api_secret,
        secure=True,
    )


def validate_image_file(uploaded_file):
    if not uploaded_file:
        raise MediaValidationError("No image file provided. Send multipart field 'image'.")
    if uploaded_file.size > MAX_IMAGE_SIZE_BYTES:
        raise MediaValidationError("Image size must not exceed 5 MB.")

    try:
        uploaded_file.seek(0)
        with Image.open(uploaded_file) as img:
            if img.format not in ALLOWED_IMAGE_FORMATS:
                raise MediaValidationError(
                    f"Unsupported image format '{img.format}'. Allowed: JPEG, PNG, WEBP, GIF."
                )
            width, height = img.size
            if width <= 0 or height <= 0 or (width * height) > MAX_IMAGE_PIXELS:
                raise MediaValidationError("Image dimensions are invalid or exceed safe resolution limits.")
            img.verify()
    except MediaValidationError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise MediaValidationError("Invalid or corrupted image file.")
    finally:
        uploaded_file.seek(0)


def upload_image(uploaded_file, folder="ecommerce/products"):
    validate_image_file(uploaded_file)
    _configure_cloudinary()
    try:
        res = cloudinary.uploader.upload(
            uploaded_file,
            folder=folder,
            resource_type="image",
            unique_filename=True,
        )
    except Exception as exc:
        raise MediaUploadError(f"Failed to upload image to CDN: {exc}") from exc

    return {
        "url": res["secure_url"],
        "public_id": res["public_id"],
        "width": res.get("width"),
        "height": res.get("height"),
        "format": res.get("format"),
        "bytes": res.get("bytes"),
    }


def delete_image(public_id):
    clean_id = (public_id or "").strip()
    if not clean_id or ".." in clean_id or not clean_id.startswith(ALLOWED_PUBLIC_ID_PREFIX):
        raise MediaValidationError(f"Invalid public_id. Must start with '{ALLOWED_PUBLIC_ID_PREFIX}'.")
    _configure_cloudinary()
    try:
        res = cloudinary.uploader.destroy(clean_id, resource_type="image", invalidate=True)
    except Exception as exc:
        raise MediaUploadError(f"Failed to delete image from CDN: {exc}") from exc
    return res.get("result")