"""Mask secrets in text before it is written into the vault.

The vault is plain markdown that gets embedded and searched, so session and
chat exports must not carry live credentials. Patterns are deliberately
conservative for free text (named token formats) and broader only where a
key name makes intent clear (api_key=..., password: ..., Bearer ...).
"""
import re

MASK = "[REDACTED]"

# (name, compiled pattern, group to mask or 0 for whole match)
_PATTERNS = [
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), 0),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), 0),
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"), 0),
    ("openai", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}"), 0),
    ("github", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{50,})"), 0),
    ("gitlab", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}"), 0),
    ("slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), 0),
    ("google-api", re.compile(r"\bAIza[0-9A-Za-z_-]{35}"), 0),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 0),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b"), 0),
    # Azure DevOps PATs: new 84-char format (contains "AZDO"), legacy 52-char base32
    ("ado-pat", re.compile(r"(?<![A-Za-z0-9])(?=[A-Za-z0-9]{84}(?![A-Za-z0-9]))[A-Za-z0-9]*AZDO[A-Za-z0-9]*"), 0),
    ("ado-pat-legacy", re.compile(r"(?<![A-Za-z0-9])[a-z2-7]{52}(?![A-Za-z0-9])"), 0),
    # any other long random-looking token: 40+ alphanumerics mixing digits, upper and lower case
    ("high-entropy", re.compile(
        # standalone only: not part of base64 blobs / integrity hashes (+ / =) or mangled paths (~ \)
        r"(?<![A-Za-z0-9+/=~\\])(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[a-z])(?=[A-Za-z0-9]*[A-Z])[A-Za-z0-9]{40,}(?![A-Za-z0-9+/=~\\])"), 0),
    ("azure-storage", re.compile(r"(AccountKey=)([A-Za-z0-9+/=]{40,})"), 2),
    ("sas-sig", re.compile(r"([?&]sig=)([A-Za-z0-9%+/=]{20,})"), 2),
    # credentials embedded in URLs: scheme://user:secret@host
    ("url-creds", re.compile(r"(\b[a-z][a-z0-9+.-]*://[^/\s:@]+:)([^@\s/]{3,})(@)"), 2),
    ("bearer", re.compile(r"(\b(?:Bearer|Basic)\s+)([A-Za-z0-9._~+/=-]{20,})"), 2),
    # key-name driven, needs ':' or '=':  api_key = "...", "password": "...", _authToken=...
    ("named-secret", re.compile(
        r"""((?:api[_-]?key|apikey|secret(?:[_-]?access)?[_-]?key|client[_-]?secret|access[_-]?token|"""
        r"""refresh[_-]?token|auth[_-]?token|_authToken|\btoken|passw(?:or)?d|\bpwd|\bpat|cx_apikey|"""
        r"""private[_-]?key|session[_-]?token|x-api-key)"""
        r"""["']?\s*[:=]\s*["']?)([^\s"'`,;)}\]\-][^\s"'`,;)}\]]{11,})""", re.I), 2),
    # CLI flags whose next argument is a secret:  --password X, --token X, --prop-value "X"
    ("flag-secret", re.compile(
        r"""(--(?:password|passwd|token|api-?key|apikey|secret|client-secret|prop-value|pat)(?:=|\s+)["']?)"""
        r"""([^\s"'`\-][^\s"'`]{7,})""", re.I), 2),
]

# values that look like placeholders, not secrets
_PLACEHOLDER = re.compile(r"^(?:<[^>]*>|\$\{?[A-Za-z_]+\}?|%[A-Za-z_]+%|x{6,}|\*{6,}|\[REDACTED\]|"
                          r"your[_-].*|example.*|changeme|true|false|null|none|undefined)$", re.I)


# code expressions that follow "token =" / "secret_key:" in source code, not secrets
_CODE = re.compile(r"^(?:process\.env|os\.environ|os\.getenv|self\.|this\.|Optional\b|str\b|string\b|"
                   r"None\b|null\b|undefined\b|\$\{|\$\(|\{\{|!Ref\b|!Sub\b|!GetAtt\b|ssm:|secretsmanager:|arn:)", re.I)


def _looks_secret(val: str) -> bool:
    """Named values must look random: letters+digits, or long. Filters prose and code."""
    if _PLACEHOLDER.match(val) or _CODE.match(val):
        return False
    has_digit = bool(re.search(r"\d", val))
    has_alpha = bool(re.search(r"[A-Za-z]", val))
    return (has_digit and has_alpha) or len(val) >= 24


def redact(text: str) -> tuple[str, int]:
    """Return (masked text, number of replacements)."""
    if not text:
        return text, 0
    count = 0
    for _name, pat, grp in _PATTERNS:
        def _sub(m, grp=grp):
            nonlocal count
            val = m.group(grp)
            if grp and not _looks_secret(val):
                return m.group(0)
            count += 1
            if grp == 0:
                return MASK
            s, e = m.span(grp)
            base = m.start(0)
            g0 = m.group(0)
            return g0[: s - base] + MASK + g0[e - base:]
        text = pat.sub(_sub, text)
    return text, count


if __name__ == "__main__":  # quick self-test
    samples = {
        "jwt": "key eyJhbGciOiJIUzUxMiJ9abc.eyJpYXQiOjE3OTQ4MTM3OTJ9xyz.q4hdJyIbnHm90mSLMIIae4Rmi done",
        "cx": 'cx configure set --prop-name cx_apikey --prop-value "abcDEF1234567890ghij"',
        "aws": "AKIAIOSFODNN7EXAMPLE and aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "url": "https://build-bot:s3cr3tP4ssw0rd@dev.azure.com/x",
        "bearer": "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
        "placeholder": 'api_key = "<your-api-key>"  password=${DB_PASSWORD}',
        "normal": "the token count was 26505 and password reset flow is documented",
        "prose": "uses token authentication and password protection via passwordless sign-in",
        "pat": "PAT: abcdefghijklmnopqrstuvwxyz0123456789abcdefghijklmnop",
        "npmrc": "//registry/:_authToken=abcdef0123456789abcdef",
        "ghp": "ghp_" + "a" * 36,
        "ado84": "use this PAT, " + "Ab3" * 25 + "AZDO" + "x9Z1E",
        "code1": "model_aws_secret_access_key: Optional[str] = None",
        "code2": 'const token = this.config.authType === "jwt"',
        "cfn": "RotatePostgreSqlSecretFunctionRole RotatePostgreSqlSecretLambdaSecurityGroupXyz",
        "sha": "deadbeefcafebabe0123456789abcdef01234567 git sha",
        "integrity": '"integrity": "sha512-FNvFGzoMLWmE6Yj9spb/zjd7yiNCHiAW9/Ab3Cd4Ef5Gh6Ij7Kl8Mn9Op0Qr1St2Uv3W==",',
        "winpath": r"C:UsersJDOE~1AppDataLocalTempclaude5ba8459ad6696622d8cb872b1844Ab",
        "refresh": "printf '%s' '" + "Zx9" * 20 + "' > refresh",
    }
    for k, v in samples.items():
        out, n = redact(v)
        print(f"{k:12} n={n}  {out}")
