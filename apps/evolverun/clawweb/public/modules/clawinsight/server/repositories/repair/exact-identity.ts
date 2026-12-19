import type {IDatabase} from '@avernet/clawweb-shared/server/db';
export const exactRecoveryIdentity = (db: IDatabase, expression: string) => db.dbType === 'sqlite'
  ? `(${expression}) COLLATE BINARY` : `CONVERT(${expression} USING utf8mb4) COLLATE utf8mb4_bin`;
