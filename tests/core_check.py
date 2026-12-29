"""Run via the portable Core Python with -I -B and a stage path."""
import io
import os
from pathlib import Path
import sys
import tempfile


def check(stage, root):
    os.environ.update(TOOLBOX_DATA_DIR=str(root), TOOLBOX_WHISPER_DIR="",
                      PATH=str(Path(os.environ["SystemRoot"])/"System32"))
    sys.path.insert(0, str(stage))
    from toolbox import create_app, config, storage
    from toolbox.helpers import ToolError
    from PIL import Image
    client = create_app({"TESTING": True}).test_client()
    png = io.BytesIO()
    with Image.new("RGB", (150, 160), "white") as img:
        img.save(png, "PNG")

    def pic():
        return io.BytesIO(png.getvalue()), "page.png"

    def post(route, **params):
        response = client.post("/api/"+route, data=params)
        assert response.status_code == 200, (route, response.json)
        result = response.json["data"]
        for f in result.get("files") or []:
            with client.get(f["url"]) as data:
                assert data.status_code == 200 and data.data, route
        return result

    post("tools/qrcode", text="Toolbox")
    post("tools/markdown-preview", text="**test**")
    post("tools/checksum", file=pic())
    post("text/convert-encoding", file=(io.BytesIO(b"abc"),"note.txt"))
    post("text/csv-to-json", file=(io.BytesIO(b"a\n1"),"table.csv"))
    post("text/json-to-csv", file=(io.BytesIO(b'[{"a":1}]'),"table.json"))
    post("image/convert", file=pic(), format="jpg")
    post("image/resize", file=pic(), percent="50")
    entry = post("image/to-pdf", files=[pic(),pic()])["files"][0]
    def pdf():
        return io.BytesIO(storage.resolve_output_file(entry["category"],entry["name"]).read_bytes()),"doc.pdf"
    post("pdf/merge", files=[pdf(),pdf()])
    post("pdf/split", file=pdf(), mode="range", pages="1")
    post("pdf/pages", file=pdf(), pages='[{"page":1,"rotation":90}]')
    post("pdf/compress", file=pdf())
    post("pdf/extract-text", file=pdf())
    post("media/subtitle-convert", file=(io.BytesIO(b"1\n00:00:00,000 --> 00:00:01,000\nHello"),"test.srt"), srt_target="vtt")
    print("PASS 15 Core tools")
    target = root / "keep.pdf"
    target.write_bytes(b"keep")
    link = config.OUTPUT_DIRS["documents"] / "escape.pdf"
    try:
        link.symlink_to(target)
    except OSError as exc:
        print("SKIP symlink", exc.errno)
    else:
        try:
            storage.delete_output_file("documents", link.name)
        except ToolError as exc:
            assert exc.code == "invalid_path" and target.read_bytes() == b"keep"
        else:
            raise AssertionError("symlink accepted")
        print("PASS file symlink protection")
    storage._close_work_dirs()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        check(Path(sys.argv[1]).resolve(), Path(folder))
