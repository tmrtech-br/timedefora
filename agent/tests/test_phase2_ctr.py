from concurrent.futures import ThreadPoolExecutor
from random import Random

from pyremoteplay.crypt import RemoteCipher, decrypt_encrypt


def test_receive_ctr_matches_reference_for_shuffled_concurrent_packets():
    rnd = Random(421)
    ordinary_iv = rnd.randbytes(16)
    wrap_iv = ((1 << 128) - 4).to_bytes(16, 'little')
    carry_iv = ((1 << 88) - 2).to_bytes(16, 'little')
    cases = [(ordinary_iv, rnd.randrange(1 << 140), rnd.randbytes(size)) for size in range(1501)]
    cases += [(iv, start + align, rnd.randbytes(size))
              for iv in (ordinary_iv, carry_iv, wrap_iv)
              for start in (0, 16, 2**40, 2**132)
              for align in range(16)
              for size in (0, 1, 15, 16, 17, 1400, 1500)]
    rnd.shuffle(cases)
    receivers = {}
    for iv in (ordinary_iv, carry_iv, wrap_iv):
        reference = RemoteCipher(bytes(16), bytes(32))
        native = RemoteCipher(bytes(16), bytes(32), native_ctr=True)
        reference.base_iv = native.base_iv = iv
        receivers[iv] = (reference, native)

    def verify(case):
        iv, offset, data = case
        reference, native = receivers[iv]
        expected = decrypt_encrypt(reference.base_key, iv, offset, data)
        assert reference.decrypt(data, offset) == expected
        assert native.decrypt(data, offset) == expected

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(verify, cases))
