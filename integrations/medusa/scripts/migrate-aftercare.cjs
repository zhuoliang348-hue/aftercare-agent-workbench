const fs = require('node:fs');
const path = require('node:path');
const { Pool } = require('pg');
require('dotenv').config({quiet:true});
(async () => {
  const pool = new Pool({ connectionString: process.env.DATABASE_URL });
  const client = await pool.connect();
  try {
    await client.query("SELECT pg_advisory_lock(hashtext('aftercare-bridge-migration'))");
    await client.query(fs.readFileSync(path.join(__dirname, '../migrations/001_aftercare_operations.sql'), 'utf8'));
    console.log('Aftercare bridge incremental migration complete');
  } finally { client.release(true); await pool.end(); }
})().catch(e => { console.error(e.message); process.exitCode = 1; });
