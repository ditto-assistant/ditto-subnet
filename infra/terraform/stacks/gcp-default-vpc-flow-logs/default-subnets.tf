provider "google" {
  project = local.project
}

data "google_compute_network" "default" {
  name    = "default"
  project = local.project
}

locals {
  default_subnets = {
    for self_link in data.google_compute_network.default.subnetworks_self_links :
    split("/", self_link)[length(split("/", self_link)) - 3] => trimprefix(self_link, "https://www.googleapis.com/compute/v1/")
  }
}

data "google_compute_subnetwork" "default" {
  for_each = local.default_subnets

  project = local.project
  region  = each.key
  name    = "default"
}

import {
  for_each = local.default_subnets

  id = each.value
  to = google_compute_subnetwork.default[each.key]
}

resource "google_compute_subnetwork" "default" {
  for_each = data.google_compute_subnetwork.default

  project                  = local.project
  region                   = each.key
  name                     = each.value.name
  network                  = each.value.network
  ip_cidr_range            = each.value.ip_cidr_range
  private_ip_google_access = each.value.private_ip_google_access

  log_config {
    aggregation_interval = "INTERVAL_5_MIN"
    flow_sampling        = 0.1
    metadata             = "EXCLUDE_ALL_METADATA"
  }

  lifecycle {
    prevent_destroy = true
    ignore_changes = [
      description,
      private_ipv6_google_access,
      secondary_ip_range,
      stack_type,
    ]
  }
}
