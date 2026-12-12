"""网关 ↔ 设备 connector 的多路复用帧格式（跑在一条 WebSocket 上，每条 WS 二进制消息是一帧）。

帧 = 4 字节流号（大端）+ 1 字节类型 + 负载。
  REQ       网关→设备  JSON {method, path, headers: [[k, v], ...]}
  REQ_BODY  网关→设备  请求体分块
  REQ_END   网关→设备  请求体结束
  RES       设备→网关  JSON {status, headers: [[k, v], ...]}
  RES_BODY  设备→网关  响应体分块
  RES_END   设备→网关  响应结束
  CANCEL    双向        中止这条流（浏览器断开 / 本机请求失败）
  HELLO     设备→网关  JSON {version, connector}（连上后的第一帧，可选）
流号由网关分配；0 号流保留给连接级消息（HELLO）。
"""
import json
import struct

REQ, REQ_BODY, REQ_END, RES, RES_BODY, RES_END, CANCEL, HELLO = range(1, 9)

CHUNK = 64 * 1024
PROTOCOL_VERSION = 1

_HEAD = struct.Struct('!IB')

# 逐跳头：代理不转发
HOP_BY_HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te', 'trailer', 'trailers',
              'transfer-encoding', 'upgrade', 'proxy-connection'}


def pack(stream, kind, payload=b''):
    if isinstance(payload, (dict, list)):
        payload = json.dumps(payload, ensure_ascii=False).encode()
    return _HEAD.pack(stream, kind) + payload


def unpack(frame):
    if len(frame) < _HEAD.size:
        raise ValueError('short frame')
    stream, kind = _HEAD.unpack_from(frame)
    return stream, kind, frame[_HEAD.size:]


def chunks(data, size=CHUNK):
    for i in range(0, len(data), size):
        yield data[i:i + size]
