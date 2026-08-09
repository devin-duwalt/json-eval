DECLARE @sql NVARCHAR(MAX) = N'';

-- 1. Drop all foreign keys first (safe even if none exist)
SELECT @sql += 'ALTER TABLE ' + QUOTENAME(SCHEMA_NAME(fk.schema_id)) + '.'
             + QUOTENAME(OBJECT_NAME(fk.parent_object_id))
             + ' DROP CONSTRAINT ' + QUOTENAME(fk.name) + ';' + CHAR(10)
FROM sys.foreign_keys fk;

EXEC sp_executesql @sql;
SET @sql = N'';

-- 2. Drop every user table in dbo
SELECT @sql += 'DROP TABLE ' + QUOTENAME(SCHEMA_NAME(schema_id)) + '.'
             + QUOTENAME(name) + ';' + CHAR(10)
FROM sys.tables
WHERE schema_id = SCHEMA_ID('dbo');

EXEC sp_executesql @sql;