import io
from PIL import Image


def jpeg(color):
    data = io.BytesIO()
    Image.new('RGB', (320, 180), color).save(data, format='JPEG')
    return data.getvalue()


CAMERA = jpeg('orange')
