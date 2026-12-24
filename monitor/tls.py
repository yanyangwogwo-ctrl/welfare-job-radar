"""Explicit, host-scoped compatibility for a verified legacy university server.

Certificate and hostname validation remain mandatory. This exception only enables
client connections to an unpatched RFC 5746 server; it does not enable the broader
ALLOW_UNSAFE_LEGACY_RENEGOTIATION option or lower the TLS security level.
"""
from __future__ import annotations

import ssl

from requests.adapters import HTTPAdapter


# A source configuration cannot silently expand this compatibility exception.
LEGACY_SERVER_HOSTS = frozenset({'www.eduhk.hk'})


class LegacyServerAdapter(HTTPAdapter):
    def __init__(self, *args, **kwargs):
        self.legacy_context = ssl.create_default_context()
        # OpenSSL's SSL_OP_LEGACY_SERVER_CONNECT is 0x4. Python builds that do not
        # expose the named constant still use the same documented OpenSSL flag.
        self.legacy_context.options |= getattr(ssl, 'OP_LEGACY_SERVER_CONNECT', 0x4)
        super().__init__(*args, **kwargs)

    def init_poolmanager(self, connections, maxsize, block=False, **kwargs):
        kwargs['ssl_context'] = self.legacy_context
        return super().init_poolmanager(connections, maxsize, block=block, **kwargs)

    def proxy_manager_for(self, proxy, **kwargs):
        # The target connection uses the exception; the proxy's own TLS context
        # is left unchanged. Normal certificate checks still run in requests.
        kwargs['ssl_context'] = self.legacy_context
        return super().proxy_manager_for(proxy, **kwargs)

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        if verify is False:
            raise ValueError('Legacy TLS compatibility still requires certificate validation.')
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(request, verify, cert)
        # requests 2.32+ supplies its own preloaded context for verify=True;
        # explicitly retain this adapter's narrowly configured client context.
        pool_kwargs['ssl_context'] = self.legacy_context
        pool_kwargs['cert_reqs'] = 'CERT_REQUIRED'
        return host_params, pool_kwargs


def configure_host_tls(session, source):
    requested = set(source.get('legacy_tls_hosts', []))
    allowed = set(source.get('allowed_hosts', []))
    if not requested <= LEGACY_SERVER_HOSTS or not requested <= allowed:
        raise ValueError('Unapproved host-specific legacy TLS configuration.')
    for host in requested:
        # Including the trailing slash avoids matching a lookalike host suffix.
        session.mount(f'https://{host}/', LegacyServerAdapter())
    chain_hosts = set(source.get('fetch_intermediate_hosts', []))
    if not chain_hosts <= allowed:
        raise ValueError('Intermediate certificates may only be fetched for a source\'s own hosts.')
    bundle = intermediate_bundle(sorted(chain_hosts)) if chain_hosts else None
    if bundle:
        session.verify = bundle


def intermediate_bundle(hosts) -> str | None:
    """A CA file for servers that leave out their intermediate certificate.

    Browsers fetch the missing certificate from the issuer address printed in
    the server's own certificate; Python does not. This does the same and adds
    what it finds to the normal trusted roots. Validation is unchanged: the
    chain must still end at a trusted root and match the host name, so an
    unexpected or forged certificate still fails.
    """
    import tempfile
    import urllib.request

    import certifi
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID

    found = []
    for host in hosts:
        try:
            certificate = x509.load_pem_x509_certificate(ssl.get_server_certificate((host, 443), timeout=15).encode())
            for _ in range(3):
                access = certificate.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
                address = next((item.access_location.value for item in access
                                if item.access_method == AuthorityInformationAccessOID.CA_ISSUERS), '')
                if not address.startswith(('http://', 'https://')):
                    break
                with urllib.request.urlopen(address, timeout=15) as reply:
                    data = reply.read(200_000)
                issuer = (x509.load_pem_x509_certificate(data) if data.lstrip().startswith(b'-----')
                          else x509.load_der_x509_certificate(data))
                if issuer.issuer == issuer.subject:
                    break  # a root: only the roots already trusted count
                found.append(issuer.public_bytes(Encoding.PEM).decode())
                certificate = issuer
        except Exception:
            continue  # leave the normal verification to report the problem
    if not found:
        return None
    with open(certifi.where(), encoding='utf-8') as roots, \
            tempfile.NamedTemporaryFile('w', suffix='.pem', delete=False, encoding='utf-8') as handle:
        handle.write(roots.read() + '\n' + '\n'.join(found))
        return handle.name
