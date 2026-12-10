// Read-only metadata/EXPLAIN diagnostic. Hard-pinned to isolated loopback DB 3307.
import dotenv from 'dotenv';
import mysql from 'mysql2/promise';
import path from 'node:path';

dotenv.config({ path: path.resolve('.env.migraciones.local'), override: true, quiet: true });
if (!process.env.DB_USER || !process.env.DB_PASSWORD) {
  throw new Error('DB_USER/DB_PASSWORD no están configurados en .env.migraciones.local');
}

const connection = await mysql.createConnection({
  host: '127.0.0.1', port: 3307, user: process.env.DB_USER,
  password: process.env.DB_PASSWORD, database: 'gnv_taller', connectTimeout: 4000,
});
try {
  const [[instance]] = await connection.query(
    'SELECT @@port AS port, DATABASE() AS db, VERSION() AS version',
  );
  if (Number(instance.port) !== 3307 || instance.db !== 'gnv_taller') {
    throw new Error('Guard de instancia rechazó una conexión distinta a gnv_taller/3307');
  }
  const [tables] = await connection.query(
    `SELECT TABLE_NAME FROM information_schema.TABLES
       WHERE TABLE_SCHEMA = DATABASE()
         AND TABLE_NAME IN ('vehiculos','inspecciones','recalificaciones','clientes')
       ORDER BY TABLE_NAME`,
  );
  const [columns] = await connection.query(
    `SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS
       WHERE TABLE_SCHEMA = DATABASE()
         AND TABLE_NAME IN ('vehiculos','inspecciones','recalificaciones')
       ORDER BY TABLE_NAME, ORDINAL_POSITION`,
  );
  const required = {
    vehiculos: ['id', 'id_cliente', 'nombre', 'apellido', 'placa', 'tipo_vehiculo', 'fecha_recalificacion', 'fecha_inspeccion', 'telefono', 'created_at'],
    inspecciones: ['id_vehiculo', 'fecha_realizada'],
    recalificaciones: ['id_vehiculo', 'fecha_realizada'],
  };
  const present = new Map();
  for (const column of columns) {
    if (!present.has(column.TABLE_NAME)) present.set(column.TABLE_NAME, new Set());
    present.get(column.TABLE_NAME).add(column.COLUMN_NAME);
  }
  const missing = Object.fromEntries(Object.entries(required).map(([table, names]) => [
    table, names.filter((name) => !present.get(table)?.has(name)),
  ]));
  const sql = `EXPLAIN SELECT v.id, v.id_cliente, v.nombre, v.apellido, v.placa,
      v.tipo_vehiculo,
      DATE_FORMAT(v.fecha_recalificacion, '%Y-%m-%d') AS fecha_recalificacion,
      DATE_FORMAT(v.fecha_inspeccion, '%Y-%m-%d') AS fecha_inspeccion,
      v.telefono, DATE_FORMAT(v.created_at, '%Y-%m-%d %H:%i:%s') AS created_at,
      ins.fecha_realizada AS fecha_inspeccion_realizada,
      rec.fecha_realizada AS fecha_recalificacion_realizada
    FROM vehiculos v
    LEFT JOIN inspecciones ins ON ins.id_vehiculo = v.id
    LEFT JOIN recalificaciones rec ON rec.id_vehiculo = v.id
    ORDER BY v.apellido, v.nombre`;
  try {
    const [plan] = await connection.query(sql);
    console.log(JSON.stringify({
      instance, tables: tables.map((row) => row.TABLE_NAME), missing,
      explain: { status: 'ok', tables: plan.map((row) => row.table) },
      write_attempted: false,
    }));
  } catch (error) {
    console.log(JSON.stringify({
      instance, tables: tables.map((row) => row.TABLE_NAME), missing,
      explain: { status: 'failed', code: error.code, errno: error.errno,
        sqlState: error.sqlState, message: error.message }, write_attempted: false,
    }));
    process.exitCode = 2;
  }
} finally {
  await connection.end();
}
