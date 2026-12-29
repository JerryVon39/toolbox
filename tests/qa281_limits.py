"""Frontend preflight checks without allocating large files during routine UI QA."""

from playwright.sync_api import expect
from workbench_check import navigate


def upload_limits(page):
    maximum = 500 * 1024**2

    def select(selector, *items):
        # Mimic disk File.size while preserving the browser's real FileList and change event.
        page.locator(selector).evaluate("""(input, items) => {
            const data = new DataTransfer();
            for (const [name, bytes, type] of items) {
                const file = new File(["x"], name, {type});
                Object.defineProperty(file, "size", {value:bytes});
                data.items.add(file);
            }
            input.files = data.files;
            input.dispatchEvent(new Event("change", {bubbles:true}));
        }""", items)

    primary = "#primary-file-input"
    total = page.locator("[data-upload-total]")
    run = page.locator("[data-run]")
    navigate(page, "pdf-merge")
    select(primary, ("A.pdf", maximum - 1, "application/pdf"), ("B.pdf", 1, "application/pdf"))
    expect(total).to_contain_text("500 MiB / 500 MiB")
    expect(run).to_be_enabled()
    select(primary, ("C.pdf", 1, "application/pdf"))
    expect(total).to_contain_text("超出 1 B")
    expect(run).to_be_disabled()
    page.locator(".file-queue-remove").last.click()
    expect(run).to_be_enabled()

    navigate(page, "burn-subtitles")
    select(primary, ("video.mp4", maximum, "video/mp4"))
    select("#field-srt", ("字幕.srt", 200, "text/plain"))
    expect(total).to_contain_text("超出 200 B")
    expect(run).to_be_disabled()

    for tool, suffix, mime in (("checksum", "bin", "application/octet-stream"),
                               ("image-convert", "png", "image/png")):
        navigate(page, tool)
        select(primary, ("A." + suffix, maximum, mime), ("B." + suffix, maximum, mime))
        expect(page.locator(".file-queue-item")).to_have_count(2)
        expect(total).to_have_count(0)
        expect(run).to_be_enabled()
        select(primary, ("C." + suffix, maximum + 1, mime))
        expect(page.locator(".file-queue-item")).to_have_count(2)
    navigate(page, "qrcode")
