from cryptography.fernet import Fernet

from budget_bot.crypto import TokenCipher


def test_roundtrip():
    c = TokenCipher(Fernet.generate_key().decode())
    enc = c.encrypt("secret-token")
    assert enc != "secret-token"
    assert c.decrypt(enc) == "secret-token"
