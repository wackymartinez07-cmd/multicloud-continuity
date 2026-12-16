resource "aws_s3_bucket" "lab" {
  bucket        = "origin-${local.name}"
  force_destroy = false
}

resource "google_storage_bucket" "lab" {
  name          = "witness-${local.name}"
  location      = "US"
  force_destroy = false
}

output "origin" {
  value = aws_s3_bucket.lab.bucket
}

output "witness" {
  value = google_storage_bucket.lab.name
}
