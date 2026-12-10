"""測試用的 PDF：執行時用程式組出來（不放任何 PDF 進 repo；Story 6.2、6.3）。

`make_pdf` 組一份最小的合法 PDF（Helvetica、每頁一段文字，可以加文件資訊的標題）。另外幾種：
- `memory_bomb_pdf`：一頁的內容由好幾個壓縮過的內容串流組成，每個解壓後約 60 MB 的空白（pypdf
  單一串流的解壓上限是 75 MB，所以每個都會解開），讀第一頁的文字時要先把它們接起來，實際用到的
  記憶體遠超過 200 MB。壓縮後只有幾百 KB。
- `slow_pdf`：`SLOW_PAGES` 頁、每頁有很多文字運算子，全部抽完在開發機要二十幾秒（逾時的測試用 1 秒的
  時間上限，遠小於讀完要的時間，機器快慢都一定逾時）。
- `broken_pdf`：開頭是 `%PDF-`，後面不是 PDF。
"""

import zlib


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _assemble(objects: list[bytes], *, root: int, info: int | None) -> bytes:
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    trailer = f"<< /Size {len(objects) + 1} /Root {root} 0 R"
    if info is not None:
        trailer += f" /Info {info} 0 R"
    out += f"trailer\n{trailer} >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _stream(data: bytes, *, compress: bool) -> bytes:
    if compress:
        packed = zlib.compress(data, 9)
        head = f"<< /Length {len(packed)} /Filter /FlateDecode >>\nstream\n".encode()
        return head + packed + b"\nendstream"
    return f"<< /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"


def make_pdf(
    pages: list[str],
    *,
    title: str | None = None,
    contents: list[list[bytes]] | None = None,
) -> bytes:
    """`pages` 每一項是一頁的文字（一行一段）；`contents` 給了就用它當每一頁的
    內容串流（壓縮過）。"""
    objects: list[bytes] = []
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")  # 1
    objects.append(b"")  # 2：Pages，最後補
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")  # 3
    page_numbers: list[int] = []
    count = len(contents) if contents is not None else len(pages)
    for index in range(count):
        if contents is not None:
            refs = []
            for data in contents[index]:
                objects.append(_stream(data, compress=True))
                refs.append(f"{len(objects)} 0 R")
            content_ref = "[" + " ".join(refs) + "]"
        else:
            lines = pages[index].splitlines() or [""]
            ops = ["BT", "/F1 12 Tf", "72 720 Td", "14 TL"]
            ops.extend(f"({_escape(line)}) Tj T*" for line in lines)
            ops.append("ET")
            objects.append(_stream("\n".join(ops).encode("latin-1"), compress=False))
            content_ref = f"{len(objects)} 0 R"
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
                f" /Resources << /Font << /F1 3 0 R >> >> /Contents {content_ref} >>"
            ).encode()
        )
        page_numbers.append(len(objects))
    kids = " ".join(f"{number} 0 R" for number in page_numbers)
    objects[1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_numbers)} >>".encode()
    info: int | None = None
    if title is not None:
        objects.append(f"<< /Title ({_escape(title)}) >>".encode("latin-1"))
        info = len(objects)
    return _assemble(objects, root=1, info=info)


def memory_bomb_pdf(*, text_bytes: int = 70_000_000) -> bytes:
    """壓縮後幾十 KB、一頁裡一個解開來 70 MB 的字串：抽文字時記憶體一路長到超過 1 GB（沒有上限時要
    讀十秒左右）。解開後的大小故意低於 pypdf 自己的單一串流上限（75 MB），不然 pypdf 會先丟它自己的
    錯誤（變成「讀不了」），和看門的執行緒搶先後。"""
    return make_pdf([], contents=[[b"BT /F1 12 Tf (" + b"A" * text_bytes + b") Tj ET"]])


# `slow_pdf` 的頁數（讀的時候要讀這麼多頁才會慢）。
SLOW_PAGES = 20


def slow_pdf(*, pages: int = SLOW_PAGES, repeats: int = 50_000) -> bytes:
    """`pages` 頁、每頁 `repeats` 個文字運算子：一頁抽文字在開發機要一秒多（記憶體遠低於 200 MiB 的
    上限；每頁的運算子再多，記憶體會長到超過上限），讀二十頁要二十幾秒。"""
    line = b"BT /F1 12 Tf 72 720 Td (slow text for the timeout test) Tj ET\n"
    return make_pdf([], contents=[[line * repeats] for _ in range(pages)])


def broken_pdf() -> bytes:
    return b"%PDF-1.7\n" + b"this is not a pdf body\n" * 100
