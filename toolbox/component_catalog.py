"""Windows x64 assets verified against upstream release metadata."""

PACKAGES = {
    "ffmpeg": {
        "label": "FFmpeg + FFprobe",
        "version": "9.1",
        "provider": "Gyan · GPL",
        "url": "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
        "sha": "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd",
        "size": 119467219,
        "unpacked": 377487360
    },
    "pandoc": {
        "label": "Pandoc",
        "version": "3.14",
        "provider": "Pandoc · GPL",
        "url": "https://github.com/jgm/pandoc/releases/download/3.14/pandoc-3.14-windows-x86_64.zip",
        "sha": "0144b96e8c7b023fd382ec5ef5bdc475e873f1019d6fa72502492df2c9a94a3b",
        "size": 43614099,
        "unpacked": 241172480
    },
    "tesseract": {
        "label": "Tesseract OCR",
        "version": "5.5.3",
        "provider": "Tesseract · Apache 2.0",
        "url": "https://github.com/tesseract-ocr/tesseract/releases/download/5.5.3/tesseract-ocr-w64-setup-5.5.3.20260724.exe",
        "sha": "bee9e3434bd94fd65387d9be28cd467a41f61b1275383b55b0f59a1331270ae4",
        "size": 26573224,
        "unpacked": 136314880
    },
    "ocr-helper": {
        "label": "OCR 解包工具",
        "version": "26.06",
        "provider": "7-Zip · LGPL 等",
        "url": "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-x64.msi",
        "sha": "6dc822569e777d9a3ecd5ffcbc22b55600af87e6c5d9810a64e8566cf5a4af9f",
        "size": 2003456,
        "unpacked": 6291456
    },
    "ocr-eng": {
        "label": "OCR · 英语",
        "version": "4.1.0",
        "provider": "tessdata_fast · Apache 2.0",
        "url": "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/eng.traineddata",
        "sha": "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2",
        "size": 4113088,
        "unpacked": 4113088
    },
    "ocr-chi_sim": {
        "label": "OCR · 简体中文",
        "version": "4.1.0",
        "provider": "tessdata_fast · Apache 2.0",
        "url": "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/chi_sim.traineddata",
        "sha": "a5fcb6f0db1e1d6d8522f39db4e848f05984669172e584e8d76b6b3141e1f730",
        "size": 2469156,
        "unpacked": 2469156
    },
    "ocr-chi_tra": {
        "label": "OCR · 繁体中文",
        "version": "4.1.0",
        "provider": "tessdata_fast · Apache 2.0",
        "url": "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/chi_tra.traineddata",
        "sha": "529c5b5797d64b126065cd55f2bb4c7fd7b15790798091b1ff259941a829330b",
        "size": 2366642,
        "unpacked": 2366642
    },
    "ocr-jpn": {
        "label": "OCR · 日语",
        "version": "4.1.0",
        "provider": "tessdata_fast · Apache 2.0",
        "url": "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/jpn.traineddata",
        "sha": "1f5de9236d2e85f5fdf4b3c500f2d4926f8d9449f28f5394472d9e8d83b91b4d",
        "size": 2471260,
        "unpacked": 2471260
    },
    "ocr-kor": {
        "label": "OCR · 韩语",
        "version": "4.1.0",
        "provider": "tessdata_fast · Apache 2.0",
        "url": "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/kor.traineddata",
        "sha": "6b85e11d9bbf07863b97b3523b1b112844c43e713df8b66418a081fd1060b3b2",
        "size": 1677415,
        "unpacked": 1677415
    }
}
