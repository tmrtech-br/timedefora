# Cofre portatil dos segredos do Time de Fora.
# Troca os .dpapi (presos ao PC/usuario) por UM arquivo criptografado com senha (AES-256 + HMAC),
# que abre em qualquer PC/usuario. Nada e impresso na tela.
# Uso (dot-source):  . .\Cofre.ps1
function New-CofreKeys([string]$Senha, [byte[]]$Salt) {
    $kdf = New-Object System.Security.Cryptography.Rfc2898DeriveBytes($Senha, $Salt, 600000, [System.Security.Cryptography.HashAlgorithmName]::SHA256)
    $k = $kdf.GetBytes(64); $kdf.Dispose()
    return @{ Enc = $k[0..31]; Mac = $k[32..63] }
}
function Protect-Cofre([string]$Texto, [string]$Senha, [string]$Arquivo) {
    $salt = New-Object byte[] 16; $iv = New-Object byte[] 16
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create(); $rng.GetBytes($salt); $rng.GetBytes($iv)
    $keys = New-CofreKeys $Senha $salt
    $aes = [System.Security.Cryptography.Aes]::Create(); $aes.Key = [byte[]]$keys.Enc; $aes.IV = $iv
    $plain = [System.Text.Encoding]::UTF8.GetBytes($Texto)
    $cipher = $aes.CreateEncryptor().TransformFinalBlock($plain, 0, $plain.Length)
    $body = [byte[]]($salt + $iv + $cipher)
    $hmac = New-Object System.Security.Cryptography.HMACSHA256(,[byte[]]$keys.Mac)
    $tag = $hmac.ComputeHash($body)
    [System.IO.File]::WriteAllBytes($Arquivo, [byte[]]([System.Text.Encoding]::ASCII.GetBytes('TDFV1') + $tag + $body))
}
function Unprotect-Cofre([string]$Arquivo, [string]$Senha) {
    $all = [System.IO.File]::ReadAllBytes($Arquivo)
    if ([System.Text.Encoding]::ASCII.GetString($all, 0, 5) -ne 'TDFV1') { throw 'Arquivo de cofre invalido.' }
    $tag = $all[5..36]; $body = $all[37..($all.Length - 1)]
    $salt = $body[0..15]; $iv = $body[16..31]; $cipher = $body[32..($body.Length - 1)]
    $keys = New-CofreKeys $Senha ([byte[]]$salt)
    $hmac = New-Object System.Security.Cryptography.HMACSHA256(,[byte[]]$keys.Mac)
    $calc = $hmac.ComputeHash([byte[]]$body)
    $diff = 0; for ($i = 0; $i -lt 32; $i++) { $diff = $diff -bor ($calc[$i] -bxor $tag[$i]) }
    if ($diff -ne 0) { throw 'Senha errada ou cofre corrompido.' }
    $aes = [System.Security.Cryptography.Aes]::Create(); $aes.Key = [byte[]]$keys.Enc; $aes.IV = [byte[]]$iv
    $plain = $aes.CreateDecryptor().TransformFinalBlock([byte[]]$cipher, 0, $cipher.Length)
    return [System.Text.Encoding]::UTF8.GetString($plain)
}
function ConvertFrom-DpapiFile([string]$Arquivo) {
    $s = (Get-Content -LiteralPath $Arquivo -Raw).Trim() | ConvertTo-SecureString
    $b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }
}
function Read-SenhaCofre([string]$Prompt, [switch]$Confirmar) {
    $a = Read-Host $Prompt -AsSecureString
    $p = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($a))
    if ($Confirmar) {
        $b = Read-Host 'Repita a senha' -AsSecureString
        $q = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($b))
        if ($p -ne $q) { throw 'As senhas nao conferem.' }
    }
    if ($p.Length -lt 12) { throw 'Use uma senha de pelo menos 12 caracteres.' }
    return $p
}
