FROM python:3.12-slim
RUN apt-get update && apt-get install -y tesseract-ocr tzdata
RUN pip install pytesseract pillow
ENV TZ=Asia/Kolkata
WORKDIR /app
COPY expiryeye_web.py .
CMD ["python", "expiryeye_web.py"]
