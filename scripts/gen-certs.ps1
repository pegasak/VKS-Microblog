# Генерация самоподписанного TLS-сертификата (Этап 7)
# Создаёт gateway/certs/server.crt и server.key. Нужен OpenSSL.
# Запуск из корня проекта:  powershell -File scripts/gen-certs.ps1
$certDir = "gateway/certs"
New-Item -ItemType Directory -Force -Path $certDir | Out-Null
openssl req -x509 -nodes -newkey rsa:2048 `
  -keyout "$certDir/server.key" -out "$certDir/server.crt" -days 365 `
  -subj "/C=RU/ST=Moscow/L=Moscow/O=VKS-Microblog/CN=localhost"
Write-Host "Сертификат создан в $certDir (server.crt, server.key)."
