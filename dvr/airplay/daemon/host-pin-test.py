"""Host check of AirPlay code pairing: phoenix-airplay built by host-build.sh.

Plays the iPhone's side of code pairing (pair-pin-start, then pair-setup-pin steps 1 and 2
with a real SRP-6a client, Apple's variant as in uxplay-lib/srp.c) and checks what the
1 Jan 2027 box tests found:
  * the code stays in the status file the menu reads after the phone closes the connection
    that asked for it (iOS does, while its owner types the code);
  * after a wrong code, the same code still works, also on a new connection that does not
    ask for a code again (iOS retries like that; UxPlay had forgotten the code by then);
  * three wrong codes since the code was shown take it off the TV and retire it; the
    phone's next request makes a new one.
Usage: python3 host-pin-test.py DAEMON. Prints HOST_PIN_TEST_PASSED or exits non-zero."""
import hashlib, json, os, plistlib, re, socket, subprocess, sys, tempfile, time
from pathlib import Path

N = int('AC6BDB41324A9A9BF166DE5E1389582FAF72B6651987EE07FC3192943DB56050A37329CBB4'
        'A099ED8193E0757767A13DD52312AB4B03310DCD7F48A9DA04FD50E8083969EDB767B0CF60'
        '95179A163AB3661A05FBD5FAAAE82918A9962F0B93B855F97993EC975EEAA80D740ADBF4FF'
        '747359D041D5C33EA71D281E446B14773BCA97B43A23FB801676BD207A436C6481F1D2B907'
        '8717461A5B9D32E688F87748544523B524B0D57D5EA77A2775D2ECFA032CFBDBF52FB37861'
        '60279004E57AE6AF874E7303CE53299CCC041C7BC308D82A5698F3A8D0C38271AE35F8E9DB'
        'FBB694B5C803D89F7AE435DE236D525F54759B65E372FCD68EF20FA7111F9E4AFF73', 16)
G = 2
USER = '9A:8B:7C:6D:5E:4F'   # the phone's pairing id (any MAC-like text)


def b(n, size=None):
    return n.to_bytes(size or (n.bit_length() + 7) // 8, 'big')


def h(*parts):
    return hashlib.sha1(b''.join(parts)).digest()


def srp_proof(salt, server_pk, code):
    """Client public key A and proof M for `code`, as an iPhone computes them."""
    pad = (N.bit_length() + 7) // 8
    B = int.from_bytes(server_pk, 'big')
    a = int.from_bytes(os.urandom(32), 'big')
    A = pow(G, a, N)
    k = int.from_bytes(h(b(N, pad), b(G, pad)), 'big')
    u = int.from_bytes(h(b(A, pad), b(B, pad)), 'big')
    x = int.from_bytes(h(salt, h(USER.encode() + b':' + code.encode())), 'big')
    S = pow((B - k * pow(G, x, N)) % N, a + u * x, N)
    K = h(b(S), b'\0\0\0\0') + h(b(S), b'\0\0\0\1')
    hn, hg = h(b(N)), h(b(G))
    M = h(bytes(i ^ j for i, j in zip(hn, hg)), h(USER.encode()), salt, b(A), b(B), K)
    return b(A), M


class Phone:
    def __init__(self, port):
        self.sock = socket.create_connection(('127.0.0.1', port), timeout=10)
        self.cseq = 0

    def request(self, path, body=None):
        self.cseq += 1
        data = plistlib.dumps(body, fmt=plistlib.FMT_BINARY) if body is not None else b''
        head = ('POST %s RTSP/1.0\r\nCSeq: %d\r\nUser-Agent: AirPlay/800.0\r\nContent-Length: %d\r\n'
                % (path, self.cseq, len(data)))
        if body is not None:
            head += 'Content-Type: application/x-apple-binary-plist\r\n'
        self.sock.sendall(head.encode() + b'\r\n' + data)
        reply = b''
        while b'\r\n\r\n' not in reply:
            chunk = self.sock.recv(65536)
            if not chunk:
                return 0, {}
            reply += chunk
        header, rest = reply.split(b'\r\n\r\n', 1)
        found = re.search(rb'(?i)content-length:\s*(\d+)', header)
        length = int(found.group(1)) if found else 0
        while len(rest) < length:
            rest += self.sock.recv(65536)
        status = int(header.split()[1])
        return status, plistlib.loads(rest) if length else {}

    def pair(self, code):
        """pair-setup-pin steps 1 and 2; returns the step-2 status (200 = code accepted)."""
        status, first = self.request('/pair-setup-pin', {'method': 'pin', 'user': USER})
        if status != 200:
            return status
        A, M = srp_proof(first['salt'], first['pk'], code)
        return self.request('/pair-setup-pin', {'pk': A, 'proof': M})[0]

    def close(self):
        self.sock.close()


def main(daemon):
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder)
        (base/'conf').write_text('name=Phoenix pin test\nmac=02:00:00:00:00:02\npin=on\n'
                                 'socket={0}/sock\nstatus={0}/status.json\nkeyfile={0}/key.pem\n'
                                 'clients={0}/clients\n'.format(base))
        log = (base/'log').open('wb')
        process = subprocess.Popen([daemon, '-c', str(base/'conf')], stdout=log, stderr=log)
        text = lambda: (base/'log').read_text(errors='replace')
        shown = lambda: json.loads((base/'status.json').read_text()).get('pin', '')
        try:
            port = None
            for _ in range(100):
                found = re.search(r'AIRPLAY_READY .*PORT=(\d+)', text())
                if found:
                    port = int(found.group(1)); break
                time.sleep(0.1)
            assert port, 'daemon did not start: ' + text()[-800:]

            def ask():
                phone = Phone(port)
                assert phone.request('/pair-pin-start')[0] == 200
                phone.close()   # as the phone does while its owner types the code
                time.sleep(0.5)
                return shown()

            code = ask()
            assert len(code) == 4 and code.isdigit(), 'code gone after the connection closed: ' + repr(code)
            assert 'AIRPLAY_PIN ' + code in text()
            wrong = '%04d' % ((int(code) + 1) % 10000)

            phone = Phone(port)
            assert phone.pair(wrong) == 470, 'a wrong code was accepted'
            phone.close()
            assert shown() == code, 'a wrong code changed the code on the TV'
            phone = Phone(port)   # iOS retries on a new connection without asking for a code
            result = phone.pair(code)
            phone.close()
            assert result == 200, 'the code on the TV was refused after one wrong code (%d)' % result
            assert ask() == code, 'asking again gave a different code before it was used up'

            for attempt in range(2):   # with the first wrong one, three since the code was shown
                phone = Phone(port)
                result = phone.pair(wrong)
                phone.close()
                assert result == 470, 'wrong code %d gave %d: %s' % (attempt + 1, result, text()[-1200:])
            time.sleep(0.5)
            assert shown() == '', 'three wrong codes left the code on the TV'
            assert 'AIRPLAY_PIN_CLEARED WHY=wrong-codes' in text()
            phone = Phone(port)   # that code is gone for good: the phone must ask for a new one
            result = phone.pair(code)
            phone.close()
            assert result == 403, 'the old code still worked after three wrong ones (%d)' % result
            fresh = ask()
            assert len(fresh) == 4 and fresh.isdigit(), 'no new code after three wrong ones'
        finally:
            process.terminate(); process.wait(10)
        assert not (base/'status.json').exists(), 'status file left behind'
        print('HOST_PIN_TEST_PASSED CODE_KEPT_AFTER_CLOSE WRONG_THEN_RIGHT THREE_WRONG_NEW_CODE')


if __name__ == '__main__':
    main(sys.argv[1])
