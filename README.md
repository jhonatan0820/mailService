# Mail Service

Microservicio en Python para enviar correos con Resend. Incluye una página web
para redactar mensajes y una API para integrarlo con otros sistemas.

Está implementado en Python y preparado para desplegarse como contenedor en la
red Docker externa `homelab`.

## Qué ofrece

- Genera y valida un token automáticamente al pulsar **Enviar**.
- Envía mensajes con texto, HTML y archivos adjuntos.
- Muestra cuántos envíos quedan durante el día.
- Limita los envíos por IP y dispositivo, con excepciones configurables.
- Guarda las claves en `application-secrets.yml`; nunca las envía al navegador.
- Incluye estado de salud y archivos para desplegarlo con Docker Compose.

## Arquitectura

```text
Cliente / navegador
        │ HTTP
        ▼
Controlador HTTP
   ├── Servicio de cuotas ── Repositorio SQLite
   ├── Servicio de tokens ── TokenService / EncryptService
   └── Servicio de correo ─ Resend API
```

El controlador recibe el formulario. Los servicios revisan el límite, preparan
el token y envían el correo. El repositorio guarda los contadores diarios.

## Qué pasa al enviar

1. El navegador manda el mensaje a Mail Service.
2. Mail Service revisa el formulario y el límite diario.
3. Solicita a TokenService un token genérico y revisa que siga activo.
   EncryptService cifra solo la información necesaria para ese token; no recibe
   el correo.
4. Si el token está activo, Mail Service envía el mensaje y sus adjuntos a Resend.

Para un envío masivo, la interfaz recibe una lista `.txt` con un destinatario
por línea. El controlador valida la lista, elimina duplicados y envía un correo
individual a cada dirección, sin máximo definido de destinatarios por
operación. Cada destinatario consume un uso diario. Si la cuota se agota a
mitad de la lista, envía hasta el límite e informa cuántos quedaron pendientes.
Las IP exentas conservan su comportamiento configurado.

Mail Service mantiene conexiones HTTPS abiertas y las reutiliza al hablar con
EncryptService, TokenService y Resend. Esto evita abrir una conexión nueva en
cada paso y reduce la espera entre solicitudes.

## Cuotas de uso

El máximo de envíos por IP o equipo se configura en `rate-limit.max-uses` y se
reinicia cada día a medianoche en la zona horaria `rate-limit.timezone`. Si una
IP o equipo está en `rate-limit.exempt-ips`, no tiene límite diario. La lista
acepta direcciones individuales o redes CIDR. El identificador del equipo se
guarda en `localStorage`; el límite por IP sigue aplicando si se borra ese
identificador.

La página muestra la IP que el servicio recibe del proxy. Para excluirla,
agrégala a `rate-limit.exempt-ips` en `application-secrets.yml` y reinicia el
contenedor. El proxy debe añadir la IP pública real al final de
`X-Forwarded-For`.

Para pruebas en la misma computadora, puedes eximir `127.0.0.1` y `::1`. Esa
excepción no exime tu IP pública cuando abres el servicio desde Homelab.

Los contadores del día actual se guardan en SQLite en el volumen
`mail-service-limits` y sobreviven a reinicios del contenedor. Los registros de
días anteriores se eliminan automáticamente. Cada intento consume un uso
después de validar el token y el mensaje, incluso si Resend rechaza el correo.
En modo masivo, cada destinatario cuenta como un intento independiente.

Detrás de un proxy inverso, Mail Service utiliza el último valor de
`X-Forwarded-For` como IP cliente. Configura el proxy para añadir la IP remota
real al final de ese encabezado. No expongas directamente el puerto del
contenedor a clientes externos.

## Configuración

Toda la configuración funcional se lee de `application-secrets.yml`. La
variable técnica `SECRETS_FILE`, definida por Compose, indica la ruta de montaje
del archivo dentro del contenedor (`/run/secrets/application-secrets.yml`). Al
arrancar, el servicio comprueba que el archivo y las llaves de Resend y
TokenService estén presentes; si falta algo, se detiene y deja el nombre de la
configuración faltante en el log, sin imprimir valores secretos.

| Clave YAML | Descripción |
| --- | --- |
| `server.port` | Puerto HTTP del microservicio; debe mantenerse en `8080` para coincidir con Docker. |
| `resend.api-key` | API key del proyecto Resend. |
| `resend.from` | Remitente autorizado en Resend. |
| `token-service.url` | URL HTTPS de TokenService. |
| `token-service.api-token` | Credencial privada para llamadas `X-Encrypt-Token`. |
| `encrypt-service.url` | URL HTTPS de EncryptService. |
| `rate-limit.database` | Ruta de la base SQLite persistente. |
| `rate-limit.max-uses` | Máximo de envíos diarios por IP o equipo. |
| `rate-limit.timezone` | Zona horaria que determina cuándo empieza el nuevo día. |
| `rate-limit.exempt-ips` | Lista de IP o redes CIDR sin límite diario. |

### Credenciales e integración con ZInventory

ZInventory utiliza Resend desde su backend Java para recuperación de contraseña
y activación de cuentas. La API key se configura allí como
`app.resend.api-key` en `backend-java/config/application-secrets.yml`; su
Compose permite pasarla como `APP_RESEND_API_KEY`. El remitente que ZInventory
usa actualmente es `Inventario <onboarding@resend.dev>`.

Mail Service guarda su API key y remitente bajo `resend.api-key` y `resend.from`
en su archivo propio de secretos. El remitente configurado es
`Mail Service <info@dotacioneszambrano.com>`. El dominio debe estar verificado
en Resend para enviar a destinatarios externos. No reutilices ni publiques
credenciales reales en este repositorio.

Para la integración servidor a servidor con TokenService, configura
`token-service.api-token` con el valor de `crypto.api-token` —o
`crypto.service-token`— de su archivo de secretos, y conserva la URL bajo
`token-service.url`. Esta credencial solo se envía a TokenService mediante
`X-Encrypt-Token`; nunca se envía al navegador. EncryptService no requiere
credenciales ni encabezados de autorización para cifrar o descifrar.

## Ejecución con Docker Compose

1. Copia `application-secrets.example.yml` a `application-secrets.yml` y
   configura allí las llaves y valores de conexión. Agrega tu IP pública en
   `rate-limit.exempt-ips` para excluirla del límite diario.
2. El microservicio consume las instancias desplegadas en
   `https://tokenservice.dotacioneszambrano.com` y
   `https://encryptservice.dotacioneszambrano.com`; cambia `token-service.url`
   o `encrypt-service.url` dentro del YAML si las URL cambian.
3. Confirma que la red Docker externa `homelab` ya existe y que el proxy inverso
   está conectado a ella.
4. Construye y arranca el servicio:

   ```sh
   docker compose up --build -d --remove-orphans mailService
   ```

Compose no publica el puerto en el host. El contenedor expone el puerto 8080
dentro de `homelab` para que el proxy inverso enrute el tráfico. TokenService y
EncryptService se consumen mediante sus dominios HTTPS; Compose no crea
contenedores duplicados para ellos. El archivo de cuotas se conserva en el
volumen nombrado `mail-service-limits`. El contenedor y el servicio Compose se
llaman `mailService`; la imagen se etiqueta `mailservice:latest` porque Docker
requiere nombres de imagen en minúsculas.

Para solicitudes con adjuntos, configura el límite del cuerpo de solicitud del
proxy inverso en al menos 36 MB.

Para revisar la salud del proceso:

```sh
docker compose ps
docker compose logs -f mailService
```

Los logs registran el inicio de la emisión, la respuesta de TokenService, la
validación del token y el resultado del envío. Ante fallos de integración,
indican el servicio y el código HTTP. No registran tokens, credenciales,
destinatarios, direcciones IP ni contenido del correo.

## Desarrollo local

Requiere Python 3.12 o superior. PyYAML y HTTPX están declarados en
`requirements.txt`.

Configura `application-secrets.yml` a partir de la plantilla. Instala las
dependencias y ejecuta desde la raíz del repositorio:

```sh
python -m pip install -r requirements.txt
python main.py
```

También se puede iniciar con `python mail_service/main.py` o
`python -m mail_service.main`.

La aplicación queda disponible en <http://localhost:8080>. La base de datos
SQLite local se crea en `data/limits.sqlite3`.

## API HTTP

Todas las respuestas JSON se envían con `Cache-Control: no-store`.

### `GET /health`

Devuelve el estado del proceso y si las credenciales de Resend y TokenService
están configuradas. No devuelve sus valores.

### `GET /api/quota`

Devuelve la IP detectada, los usos del día, los disponibles y si la IP está
exenta. Requiere `X-Client-Id`, generado por el navegador.

### `POST /api/send-frontend`

Genera y valida un token genérico mediante EncryptService y TokenService antes
de enviar. Requiere `X-Client-Id`; el navegador no envía el token. Este endpoint
es para el front y consume la cuota diaria por IP y equipo: cada destinatario
procesado consume un uso, aunque Resend rechace la entrega.

```json
{
  "to": "destinatario@ejemplo.com",
  "subject": "Asunto del mensaje",
  "text": "Versión de texto opcional",
  "html": "<p>Versión HTML opcional</p>"
}
```

Debe proporcionarse al menos `text`, `html` o un adjunto. El cuerpo de la solicitud está
limitado a 36 MB; texto y HTML combinados admiten hasta 100 KB. Se aceptan hasta
10 adjuntos y 24 MB de archivos en total. Cada adjunto se envía en Base64 con
`filename` y `content`, de acuerdo con el contrato de Resend. El asunto admite
hasta 200 caracteres. Una respuesta exitosa incluye el identificador del
mensaje devuelto por Resend.

Para el envío masivo, el mismo endpoint acepta `recipients` en lugar de `to`.
La interfaz acepta archivos `.txt`, ignora líneas en blanco y destinatarios
repetidos, sin límite de cantidad por lista. El cuerpo HTTP mantiene el límite
general del servicio de 36 MB. El servicio reserva de forma atómica los usos
disponibles y envía hasta agotarlos. La respuesta resume los correos enviados,
los que Resend no aceptó y los que quedaron pendientes por el límite diario.

```json
{
  "recipients": ["persona1@ejemplo.com", "persona2@ejemplo.com"],
  "subject": "Aviso",
  "text": "Mensaje enviado individualmente a cada destinatario"
}
```

### `POST /api/send-backend`

Canal para llamadas desde otros backends. No consume la cuota diaria del front.
El servicio llamador debe obtener un token activo de TokenService y enviarlo en
`Authorization: Bearer <token>`. Mail Service valida ese mismo token con
TokenService y no genera otro. La credencial `token-service.api-token` en el
archivo de secretos es privada de Mail Service y se usa para comunicarse con
TokenService; el llamador no debe enviarla.

```http
POST /api/send-backend
Authorization: Bearer <token-generado-por-TokenService>
Content-Type: application/json
```

Para un destinatario, el cuerpo es igual al del endpoint del front. Se puede
incluir `attachments` con el archivo en Base64:

```json
{
  "to": "destinatario@ejemplo.com",
  "subject": "Documentos adjuntos",
  "text": "Adjunto los documentos solicitados.",
  "attachments": [
    {
      "filename": "documento.pdf",
      "content": "JVBERi0xLjQK...",
      "contentType": "application/pdf"
    }
  ]
}
```

Para varios destinatarios, reemplaza `to` por `recipients`. El servicio envía
un mensaje individual a cada dirección y copia los mismos adjuntos en cada
correo:

```json
{
  "recipients": ["persona1@ejemplo.com", "persona2@ejemplo.com"],
  "subject": "Documentos",
  "text": "Adjunto los documentos solicitados.",
  "attachments": [
    {
      "filename": "documento.pdf",
      "content": "JVBERi0xLjQK...",
      "contentType": "application/pdf"
    }
  ]
}
```

La respuesta masiva informa `requested`, `sent` y `failed`; revisa el resultado
porque Resend puede aceptar unos mensajes y rechazar otros. Un `401` indica que
el token falta, está inactivo o fue rechazado por TokenService. Un `502` indica
un fallo al validar el token o entregar el correo. El cuerpo viaja como JSON
por HTTPS; EncryptService se usa para las llamadas internas a TokenService,
no para cifrar el mensaje de correo.

## Estructura del repositorio

```text
.
├── main.py                # Punto de entrada del microservicio
├── mail_service/
│   ├── config.py          # Configuración y carga de secretos
│   ├── controllers/       # Rutas y contrato HTTP
│   ├── services/          # Correo, tokens y cuotas
│   └── repositories/      # Persistencia SQLite
├── static/
│   └── index.html         # Interfaz web
├── application-secrets.example.yml # Plantilla de secretos
├── requirements.txt       # Dependencias Python
├── Dockerfile             # Imagen Python no-root con healthcheck
├── docker-compose.yml     # Despliegue en la red homelab
└── README.md
```
