"""知识库与混合检索测试公共桩服务与多格式文档构造器。"""
from __future__ import annotations

import http.server
import io
import json
import math
import threading
from typing import Any

import openpyxl
from docx import Document as DocxDocument
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


class ControlledModelServer:
    """实现标准 `/v1/embeddings` 与 `/v1/rerank` HTTP 协议，支持语义簇向量映射与故障注入。"""

    # 384 维语义簇映射：让字面不同但同义的中文短语拥有高余弦相似度
    SEMANTIC_TOPICS: tuple[tuple[str, ...], ...] = (
        ("退款", "退货", "原路退回", "逆向资金", "退款申请", "撤单返款"),
        ("支付", "回调", "验签", "幂等", "账单", "交易流水"),
        ("鉴权", "令牌", "越权", "权限", "登录", "jwt"),
        ("限流", "熔断", "降级", "并发", "超时", "重试"),
        ("缺陷", "故障", "崩溃", "报错", "异常", "线上事故"),
    )

    def __init__(self) -> None:
        self.embed_fail = False
        self.rerank_fail = False
        self.embed_call_texts: list[str] = []
        self.rerank_calls: int = 0
        self.dim = 384
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
                if self.path.endswith("/embeddings"):
                    if parent.embed_fail:
                        self.send_response(503)
                        self.end_headers()
                        self.wfile.write(b'{"error":"embedding upstream unavailable"}')
                        return
                    inputs = body.get("input", [])
                    if isinstance(inputs, str):
                        inputs = [inputs]
                    parent.embed_call_texts.extend(inputs)
                    data = [
                        {"object": "embedding", "index": idx, "embedding": parent.encode(t)}
                        for idx, t in enumerate(inputs)
                    ]
                    resp = {"object": "list", "model": body.get("model", "bge-small-zh"), "data": data}
                    raw = json.dumps(resp).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if self.path.endswith("/rerank"):
                    parent.rerank_calls += 1
                    if parent.rerank_fail:
                        self.send_response(502)
                        self.end_headers()
                        self.wfile.write(b'{"error":"rerank backend timeout"}')
                        return
                    query = str(body.get("query", ""))
                    docs = body.get("documents", [])
                    results = []
                    for idx, doc in enumerate(docs):
                        # 优先提升包含精确关键词或同语义簇的片段
                        q_vec = parent.encode(query)
                        d_vec = parent.encode(doc)
                        sim = sum(a * b for a, b in zip(q_vec, d_vec))
                        bonus = (
                            0.25
                            if any(w in doc for w in ("原路退回", "幂等", "签名"))
                            and any(w in query for w in ("退货", "返款", "回调"))
                            else 0.0
                        )
                        score = round(min(0.999, max(0.01, (sim + 1.0) / 2.0 * 0.75 + bonus)), 6)
                        results.append({"index": idx, "relevance_score": score})
                    results.sort(key=lambda x: x["relevance_score"], reverse=True)
                    raw = json.dumps({"results": results}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                self.send_response(404)
                self.end_headers()

            def log_message(self, *args: Any) -> None:
                pass

        self._srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def encode(self, text_val: str) -> list[float]:
        vec = [0.0] * self.dim
        # 前 5 个主语义轴对应 5 大业务语义簇
        for topic_idx, words in enumerate(self.SEMANTIC_TOPICS):
            hits = sum(1 for w in words if w in text_val)
            if hits:
                for offset in range(topic_idx * 16, (topic_idx + 1) * 16):
                    vec[offset] += 2.0 * hits
        # 其余维度叠加字符特征保证区分度
        for ch in text_val:
            slot = 80 + (ord(ch) % (self.dim - 80))
            vec[slot] += 0.15
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [round(v / norm, 6) for v in vec]

    def start(self) -> ControlledModelServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


def build_two_page_pdf_bytes() -> bytes:
    """使用 pypdf 动态生成包含 2 页可提取文本的真实 PDF 字节流。"""
    writer = PdfWriter()
    for _page_no, line in ((1, "Page1 Payment Gateway SLA 99.99"), (2, "Page2 Refund Settlement Rule T+1")):
        page = writer.add_blank_page(width=400, height=200)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 20 120 Td ({line}) Tj ET".encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def build_docx_bytes() -> bytes:
    """使用 python-docx 生成包含标题与表格的真实 Word 文件。"""
    doc = DocxDocument()
    doc.add_heading("风控审核规则", level=1)
    doc.add_paragraph("大额交易超过五万元必须触发人工复核与短信二次校验。")
    tbl = doc.add_table(rows=2, cols=3)
    tbl.rows[0].cells[0].text = "规则编码"
    tbl.rows[0].cells[1].text = "触发阈值"
    tbl.rows[0].cells[2].text = "处置动作"
    tbl.rows[1].cells[0].text = "RISK_001"
    tbl.rows[1].cells[1].text = "50000元"
    tbl.rows[1].cells[2].text = "人工复核并冻结出金"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def build_xlsx_bytes() -> bytes:
    """使用 openpyxl 生成真实 Excel 工作簿。"""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "错误码映射"
    ws.append(["错误码", "含义", "排查建议"])
    ws.append(["ERR_PAY_409", "支付单幂等冲突", "检查商户订单号是否重复提交"])
    ws.append(["ERR_AUTH_403", "项目越权拦截", "确认用户是否属于目标项目成员"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
