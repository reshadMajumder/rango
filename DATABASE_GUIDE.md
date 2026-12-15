# Rango Framework - Database Management Guide

## Overview
Rango Framework uses Tortoise ORM with Aerich for database migrations, providing a Django-like experience for database management.

## Database Workflow

### 1. Initial Setup (First Time Only)

After creating a new project, you need to initialize the database:

```bash
# Initialize Aerich configuration
python manage.py initdb
```

This command will:
- Initialize Aerich configuration (`aerich init -t project.settings.TORTOISE_ORM`)
- Create the initial database (`aerich init-db`)
- Set up the migration system

### 2. Development Workflow

#### When you create or modify models:

```bash
# Create migration files
python manage.py makemigrations "description of changes"

# Apply migrations to database
python manage.py migrate
```

#### Check migration status:
```bash
python manage.py migrate_status
```

### 3. Production Safety

The framework is designed to be production-safe:

- **No automatic migrations**: Database schema changes must be explicitly applied
- **Manual migration control**: You control when and how migrations are applied
- **Checked DB connection**: The server connects on startup and stops if it can't
- **Migration tracking**: Aerich tracks applied migrations
- **Rollback support**: Aerich supports migration rollbacks

### 4. Available Commands

| Command | Description | Django Equivalent |
|---------|-------------|-------------------|
| `initdb` | Initialize database and Aerich config | `migrate` (first time) |
| `makemigrations` | Create migration files | `makemigrations` |
| `migrate` | Apply migrations | `migrate` |
| `migrate_status` | Show migration status | `showmigrations` |

### 5. Example Workflow

```bash
# 1. Create a new project
rango startproject myproject
cd myproject

# 2. Create an app
python manage.py startapp blog

# 3. Initialize database (first time only)
python manage.py initdb

# 4. Modify models in apps/blog/models.py
# ... make changes to models ...

# 5. Create migrations
python manage.py makemigrations "add blog models"

# 6. Apply migrations
python manage.py migrate

# 7. Start development server
python manage.py runserver
```

### 6. Advanced Aerich Commands

For advanced database operations, you can use Aerich directly:

```bash
# Show migration history
aerich history

# Undo the last migration
aerich downgrade

# Show migrations that are not applied yet
aerich heads

# Create migration without applying
aerich migrate --name "migration_name"
```

### 7. SQLite and Postgres

New projects use SQLite, which needs no setup. For anything you plan to deploy, develop
on Postgres too, because SQLite cannot make every schema change:

```bash
pip install "rango-api[postgres]"
export DATABASE_URL=postgres://user:password@localhost:5432/mydb
```

Migrations are written for one kind of database. After switching, delete the
`migrations/` folder and run `initdb` again on the new, empty database.

| Change to an existing table | SQLite | Postgres |
|---|---|---|
| Add a column that is nullable or has a `default` | Yes | Yes |
| Remove a column, add an index, add a model | Yes | Yes |
| Change a column's type, length or `null` | No: `makemigrations` fails, nothing changes | Yes |
| Add a foreign key | Only by editing the migration, see below | Yes |

A required column needs a `default`. `db_default` alone does not work.

#### Adding a foreign key on SQLite

After `makemigrations`, and **before** `migrate`, open the new file in
`migrations/models/`. In `upgrade`, join the two statements

```sql
ALTER TABLE "books" ADD "author_id" INT;
ALTER TABLE "books" ADD CONSTRAINT "fk_..." FOREIGN KEY ("author_id") REFERENCES "author" ("id") ON DELETE CASCADE;
```

into one:

```sql
ALTER TABLE "books" ADD "author_id" INT REFERENCES "author" ("id") ON DELETE CASCADE;
```

In `downgrade`, delete the `DROP FOREIGN KEY` line. Then run `migrate`.

If you already ran `migrate` and it failed, the column was added without its foreign
key. Remove it with `ALTER TABLE "books" DROP COLUMN "author_id";`, then edit the file
as above and run `migrate` again.

#### Don't use `tortoise migrate`

Tortoise ORM 1.x has its own migration commands, and may recommend them. Rango does not
use them. With Tortoise 1.1.9 on SQLite, removing or changing a column of a table also
**deletes the rows in other tables that point to it**, and still reports success.

### 8. Best Practices

1. **Always create migrations** after model changes
2. **Test migrations** in development before production
3. **Backup database** before applying migrations in production
4. **Use descriptive migration names** for better tracking
5. **Review migration files** before applying them

### 9. Troubleshooting

#### Database not initialized error:
```bash
python manage.py initdb
```

#### Migration conflicts:
```bash
# Check status
python manage.py migrate_status

# Resolve conflicts manually
aerich heads
```

#### Reset database (development only):
```bash
# Delete database file
rm db.sqlite3

# Reinitialize
python manage.py initdb
```

## Security Notes

- **Production**: Never run `initdb` in production
- **Backups**: Always backup before migrations in production
- **Testing**: Test migrations in staging environment first
- **Rollback**: Keep rollback plan ready for production migrations
