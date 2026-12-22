FROM node:22-bookworm-slim
WORKDIR /srv/medusa
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY . .
EXPOSE 9000
CMD ["sh", "-c", "npx medusa db:migrate && node scripts/migrate-aftercare.cjs && npx medusa develop --host 0.0.0.0"]
