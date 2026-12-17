try:
    import pymysql

    pymysql.install_as_MySQLdb()
except ImportError:
    # PyMySQL is only required when using MySQL; PostgreSQL 18 uses psycopg.
    pass
