"""Routing rules for services that run on this computer."""
from ipaddress import ip_address
from urllib.parse import urlsplit
from functools import lru_cache
import os


def tls_context(*, trust_env=True):
    """Reuse verified CA loading without sharing clients across event loops.

    HTTPX otherwise loads the same CA bundle again for each proxy transport.
    Certificate environment changes select a new context; proxy discovery and
    certificate verification remain HTTPX's normal behavior.
    """
    return _tls_context(trust_env, os.environ.get('SSL_CERT_FILE') if trust_env else None,
                        os.environ.get('SSL_CERT_DIR') if trust_env else None)


@lru_cache(maxsize=4)
def _tls_context(trust_env, cert_file, cert_dir):
    import httpx
    return httpx.create_ssl_context(trust_env=trust_env)


def system_tls_context():
    """系统证书库上下文，用于本机 HTTPS 被中间人替换的场景。

    Python 默认只信任 certifi 打包的 CA。本机装了做 HTTPS 扫描的安全软件，
    或经过会替换证书的代理 / 网关时，服务器返回的是本机自签证书：浏览器按
    系统根证书库访问正常，而 Python 报 ``self-signed certificate``。这里改用
    操作系统证书库；取不到时返回 ``None``，调用方保持原有校验行为，绝不静默
    跳过校验。

    优先用 truststore；它不可用时（运行进程可能是不带该包的系统解释器、或打包
    exe 未收集）改用标准库 ``ssl.enum_certificates`` 读取 Windows 根/中间证书，
    这样任何 Python 3.10+ 都能用，不新增运行时依赖。
    """
    return _system_tls_context()


@lru_cache(maxsize=1)
def _system_tls_context():
    import ssl
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        pass
    try:
        roots = ssl.enum_certificates('ROOT') + ssl.enum_certificates('CA')
    except (AttributeError, OSError):
        return None
    if not roots:
        return None
    context = ssl.create_default_context()
    loaded = 0
    for cert, encoding, _trust in roots:
        # Windows 证书库枚举出来是 DER（x509_asn），部分平台给 PEM（x509）。
        # 个别证书解析失败不能中断整库加载，否则一张坏证书就让回退彻底失效。
        try:
            if encoding == 'x509_asn':
                context.load_verify_locations(cadata=ssl.DER_cert_to_PEM_cert(cert))
            elif encoding == 'x509':
                context.load_verify_locations(cadata=cert.decode('ascii'))
            else:
                continue
            loaded += 1
        except (ssl.SSLError, ValueError, UnicodeDecodeError):
            continue
    return context if loaded else None


def is_loopback_url(url: str) -> bool:
    try:
        host = (urlsplit(str(url)).hostname or '').lower()
        if host == 'localhost':
            return True
        return ip_address(host).is_loopback
    except ValueError:
        return False
