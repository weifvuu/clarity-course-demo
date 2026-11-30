from app.config import settings
from app.database import Database

if __name__ == '__main__':
    Database(settings.database_url).initialize()
    print('Clarity database schema initialized.')
