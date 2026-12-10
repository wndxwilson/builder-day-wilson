import base64
import io

from PIL import Image


def jpeg(color):
    data = io.BytesIO()
    Image.new('RGB', (320, 180), color).save(data, format='JPEG')
    return base64.b64encode(data.getvalue()).decode('ascii')


CAMERA = jpeg('orange')
