# Guía para ponerlo a correr (2 a 4 horas)

Hazlo en este orden. Si algo falla, copia el error completo y pégamelo.

## 0. Instala las herramientas (Mac, Terminal)

```bash
brew install terraform awscli gh python@3.13
gh auth login          # entra con tu cuenta de GitHub
```

## 1. AWS: cuenta y un usuario para Terraform (lo que más tarda)

1. Crea la cuenta en https://aws.amazon.com (pide tarjeta; este proyecto cuesta centavos o $0).
2. Entra como root y crea un **presupuesto** de $5: Billing → Budgets → Create budget. Así te avisa si algo cuesta dinero.
3. IAM → Users → Create user → nombre `terraform-admin` → Attach policies directly → `AdministratorAccess`.
4. Abre el usuario → Security credentials → Create access key → "Command Line Interface".
5. En Terminal:
   ```bash
   aws configure        # pega las dos llaves; región: us-east-1; formato: json
   aws sts get-caller-identity   # debe mostrar tu cuenta
   ```

> Estas llaves son solo para que Terraform cree la infraestructura desde tu Mac.
> El pipeline en GitHub **no** usa llaves: usa OIDC (ver punto 4 de "Qué decir en la entrevista").

## 2. Sube el código a GitHub

```bash
cd news-data-pipeline
git init -b main          # la rama TIENE que llamarse main (AWS solo confía en main)
git add -A
git commit -m "News data pipeline: S3 ingestion, Terraform, CI/CD, reproducible training"
gh repo create news-data-pipeline --public --source=. --push
```

## 3. Crea la infraestructura con Terraform

Cambia `TUUSUARIO` por tu usuario de GitHub. El nombre del bucket tiene que ser único en todo AWS.

```bash
cd infra
terraform init
terraform plan  -var bucket_name=news-pipeline-abner-2026 -var github_repo=TUUSUARIO/news-data-pipeline
terraform apply -var bucket_name=news-pipeline-abner-2026 -var github_repo=TUUSUARIO/news-data-pipeline
cd ..
```

Al final te muestra `pipeline_role_arn` y `bucket_name`. Los necesitas en el próximo paso.

## 4. Conecta GitHub con AWS y NewsAPI

```bash
gh secret set NEWSAPI_KEY                 # pega tu API key de newsapi.org
gh variable set AWS_ROLE_ARN --body "arn:aws:iam::...:role/news-pipeline-github"
gh variable set BUCKET_NAME  --body "news-pipeline-abner-2026"
gh variable set AWS_REGION   --body "us-east-1"
```

En GitHub: tu repo → Settings → Environments → New environment → `production` →
marca **Required reviewers** y ponte a ti. Así ningún release sale sin aprobación.

## 5. Córrelo

```bash
gh workflow run "Daily pipeline"
gh run watch
```

Tienes que ver tres cosas en verde: **ingest**, **train** y **reproduce**.
En la pestaña Actions, el resumen de la corrida muestra la versión del dataset y el accuracy.

Si `train` dice "not enough data yet", NewsAPI devolvió pocas noticias. Vuelve a correrlo
más tarde: cada corrida añade datos y crea una nueva versión del dataset.

## 6. Tu primer release

```bash
git tag v0.1.0
git push origin v0.1.0
```

Ve a Actions → Release → aprueba el despliegue a `production`. Se crea el release con su checksum.

## 7. Seguridad al terminar

Cuando ya no vayas a usar Terraform, desactiva las llaves de `terraform-admin`
(IAM → Users → Security credentials → Deactivate). Nunca las subas a GitHub.

---

# Qué decir en la entrevista (apréndete esto)

1. **¿Qué es?** Mi proyecto de clase del News Pipeline, llevado a la nube. Baja noticias todos los días, las guarda en S3 como datasets con versión y entrena un clasificador que cualquiera puede reproducir.
2. **¿Por qué la subida es segura de repetir?** Cada archivo se nombra con el hash de su contenido. Si el trabajo se cae y lo corro otra vez, el mismo contenido da el mismo nombre, y el código ve que ya existe con el checksum correcto y no lo sube de nuevo. Después de cada subida verifico el SHA-256.
3. **¿Por qué el catálogo se actualiza después de subir?** Para que nunca apunte a un archivo que no existe o que quedó a medias. El orden es: subir, verificar y luego registrar.
4. **¿Cómo entra GitHub a AWS sin llaves?** Con OIDC. GitHub le da al workflow un token temporal y AWS solo deja asumir el rol si el token viene de la rama `main` de mi repo. El rol solo puede leer y escribir en ese bucket. No puede borrar.
5. **¿Cómo sabes que el entrenamiento es reproducible?** Cada corrida guarda la versión del dataset, la versión del código, los parámetros y un hash de las predicciones. Un segundo job, en otra máquina, vuelve a entrenar y tiene que dar exactamente lo mismo.
6. **¿Por qué el split por hash?** Para que una noticia siempre caiga en el mismo grupo (entrenamiento o prueba), aunque el dataset crezca.
7. **¿Qué le falta?** El estado de Terraform es local (lo próximo es guardarlo en S3 con locking), alertas cuando falle y volver a añadir el resumen con Gemini.

**Sé honesto:** lo construí en diciembre de 2026 con ayuda de IA y lo entiendo pieza por pieza.
Es un proyecto personal, no experiencia en producción. ITERRA valora eso: piden que digas lo que hiciste de verdad.
