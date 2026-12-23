"""Where uploaded photos live.

local: the UPLOAD_FOLDER on this server. Fine for development and the demo, but Render's disk is wiped on
every deploy, so real growers' photos would vanish.
db: a table in the app's own database. Survives deploys with nothing else to set up, but uses the database's space
(about 150 KB a photo), so it suits a small start.
s3: an S3-compatible bucket (Cloudflare R2, Amazon S3, ...). The bucket stays private; /media/<name>
checks the visitor is signed in, then redirects to a link that works for 10 minutes.
"""
import os

from flask import abort, current_app, make_response, redirect, send_from_directory

LINK_SECONDS = 600


class LocalStorage:
    def put(self, name, data):
        folder = current_app.config['UPLOAD_FOLDER']
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), 'wb') as fh:
            fh.write(data)

    def delete(self, name):
        path = os.path.join(current_app.config['UPLOAD_FOLDER'], os.path.basename(name))
        try:
            os.remove(path)
        except FileNotFoundError:
            pass                    # already gone counts as deleted

    def response(self, name):
        resp = send_from_directory(current_app.config['UPLOAD_FOLDER'], name, max_age=86400)
        resp.headers['Cache-Control'] = 'private, max-age=86400'
        return resp


class DbStorage:
    """Part of the current transaction: a photo is kept only if the record that shows it is."""
    def put(self, name, data):
        from ..models import StoredPhoto, db
        db.session.add(StoredPhoto(name=name, data=data))

    def delete(self, name):
        from ..models import StoredPhoto
        StoredPhoto.query.filter_by(name=name).delete(synchronize_session=False)

    def response(self, name):
        from ..models import StoredPhoto, db
        row = db.session.get(StoredPhoto, name)
        if row is None:
            abort(404)
        resp = make_response(row.data)
        resp.headers['Content-Type'] = 'image/jpeg'
        resp.headers['Cache-Control'] = 'private, max-age=86400'
        return resp


class S3Storage:
    def __init__(self, cfg):
        import boto3
        from botocore.config import Config
        self.bucket = cfg['S3_BUCKET']
        self.client = boto3.client(
            's3', endpoint_url=cfg['S3_ENDPOINT_URL'] or None, region_name=cfg['S3_REGION'] or None,
            aws_access_key_id=cfg['S3_ACCESS_KEY_ID'], aws_secret_access_key=cfg['S3_SECRET_ACCESS_KEY'],
            config=Config(signature_version='s3v4', retries={'max_attempts': 3}))

    def put(self, name, data):
        self.client.put_object(Bucket=self.bucket, Key=name, Body=data, ContentType='image/jpeg',
                               CacheControl='private, max-age=86400')

    def delete(self, name):
        self.client.delete_object(Bucket=self.bucket, Key=name)     # S3 treats a missing key as success

    def response(self, name):
        url = self.client.generate_presigned_url('get_object', Params={'Bucket': self.bucket, 'Key': name},
                                                 ExpiresIn=LINK_SECONDS)
        resp = redirect(url, 302)
        resp.headers['Cache-Control'] = f'private, max-age={LINK_SECONDS // 2}'
        return resp


def backend():
    ext = current_app.extensions
    if 'greeni_storage' not in ext:
        kind = current_app.config['STORAGE']
        ext['greeni_storage'] = (S3Storage(current_app.config) if kind == 's3' else DbStorage() if kind == 'db'
                                 else LocalStorage())
    return ext['greeni_storage']


def put(name, data):
    backend().put(name, data)


def response(name):
    return backend().response(name)


def delete(name):
    backend().delete(name)
