#!/usr/bin/env python3

import argparse
import json
import subprocess
import sys

REGION = "us-east-1"
VPC_ID = None


def aws_cli(*args):
    result = subprocess.run(
        ["aws", *args,
         "--region", REGION,
         "--output", "json",
         "--no-cli-pager"],
        capture_output=True,
        text=True,
        check=True
    )
    return json.loads(result.stdout)


def verify_vpc():
    response = aws_cli(
        "ec2", "describe-vpcs",
        "--vpc-ids", VPC_ID
    )

    vpc = response["Vpcs"][0]

    passed = (
        vpc["CidrBlock"] == "10.0.0.0/16"
        and vpc["State"] == "available"
        and vpc["IsDefault"] is False
    )

    print(f"TC-001 - VPC: {'PASS' if passed else 'FAIL'}")
    return passed



def verify_subnets():
    response = aws_cli(
        "ec2", "describe-subnets",
        "--filters", f"Name=vpc-id,Values={VPC_ID}"
    )

    subnets = response["Subnets"]

    zones = {s["AvailabilityZone"] for s in subnets}
    expected_zones = {
        "us-east-1a", "us-east-1b", "us-east-1c"
    }

    results = []

    passed = zones == expected_zones
    print(f"TC-002 - Availability Zones: {'PASS' if passed else 'FAIL'}")
    results.append(passed)

    for test_id, tier, offset, public in [
        ("TC-003", "public", 0, True),
        ("TC-004", "app", 10, False),
        ("TC-005", "database", 20, False)
    ]:
        matching = [
            s for s in subnets
            if any(
                t["Key"] == "Name"
                and t["Value"].startswith(f"utc-app-dev-{tier}-")
                for t in s.get("Tags", [])
            )
        ]

        expected = {
            (f"us-east-1{az}", f"10.0.{offset+i}.0/24")
            for i, az in enumerate("abc")
        }

        actual = {
            (s["AvailabilityZone"], s["CidrBlock"])
            for s in matching
        }

        passed = (
            len(matching) == 3
            and actual == expected
            and all(
                s["MapPublicIpOnLaunch"] == public
                and s["State"] == "available"
                for s in matching
            )
        )

        print(f"{test_id} - {tier} subnets: {'PASS' if passed else 'FAIL'}")
        results.append(passed)

    return all(results) and len(subnets) == 9



def verify_dns():
    support = aws_cli(
        "ec2", "describe-vpc-attribute",
        "--vpc-id", VPC_ID,
        "--attribute", "enableDnsSupport"
    )

    hostnames = aws_cli(
        "ec2", "describe-vpc-attribute",
        "--vpc-id", VPC_ID,
        "--attribute", "enableDnsHostnames"
    )

    passed = (
        support["EnableDnsSupport"]["Value"] is True
        and hostnames["EnableDnsHostnames"]["Value"] is True
    )

    print(f"TC-006 - VPC DNS: {'PASS' if passed else 'FAIL'}")
    return passed



def verify_routes():
    subnets = aws_cli(
        "ec2", "describe-subnets",
        "--filters", f"Name=vpc-id,Values={VPC_ID}"
    )["Subnets"]

    tables = aws_cli(
        "ec2", "describe-route-tables",
        "--filters", f"Name=vpc-id,Values={VPC_ID}"
    )["RouteTables"]

    results = []

    for tier in ["public", "app", "database"]:
        expected_ids = {
            s["SubnetId"] for s in subnets
            if any(
                t["Key"] == "Name"
                and t["Value"].startswith(f"utc-app-dev-{tier}-")
                for t in s.get("Tags", [])
            )
        }

        matching = [
            table for table in tables
            if {
                a["SubnetId"]
                for a in table["Associations"]
                if "SubnetId" in a
            } == expected_ids
            and len(expected_ids) == 3
        ]

        passed = len(matching) == 1

        if passed:
            routes = matching[0]["Routes"]

            local = any(
                r.get("DestinationCidrBlock") == "10.0.0.0/16"
                and r.get("GatewayId") == "local"
                and r.get("State") == "active"
                for r in routes
            )

            defaults = [
                r for r in routes
                if r.get("DestinationCidrBlock") == "0.0.0.0/0"
            ]

            if tier == "public":
                passed = (
                    local
                    and len(defaults) == 1
                    and defaults[0].get("GatewayId", "").startswith("igw-")
                    and defaults[0].get("State") == "active"
                )
            else:
                passed = local and not defaults

        print(f"Route table - {tier}: {'PASS' if passed else 'FAIL'}")
        results.append(passed)

    print(f"TC-007 - Public routing: {'PASS' if results[0] else 'FAIL'}")
    print(f"TC-008 - Private routing: {'PASS' if all(results[1:]) else 'FAIL'}")

    return all(results)



def verify_gateways():
    gateways = aws_cli(
        "ec2", "describe-internet-gateways",
        "--filters", f"Name=attachment.vpc-id,Values={VPC_ID}"
    )["InternetGateways"]

    nat = aws_cli(
        "ec2", "describe-nat-gateways",
        "--filter", f"Name=vpc-id,Values={VPC_ID}"
    )["NatGateways"]

    endpoints = aws_cli(
        "ec2", "describe-vpc-endpoints",
        "--filters", f"Name=vpc-id,Values={VPC_ID}"
    )["VpcEndpoints"]

    tables = aws_cli(
        "ec2", "describe-route-tables",
        "--filters", f"Name=vpc-id,Values={VPC_ID}"
    )["RouteTables"]

    igw_ids = {
        g["InternetGatewayId"]
        for g in gateways
        if any(
            a["VpcId"] == VPC_ID
            and a["State"] == "available"
            for a in g["Attachments"]
        )
    }

    igw_ok = len(igw_ids) == 1 and any(
        r.get("GatewayId") in igw_ids
        and r.get("DestinationCidrBlock") == "0.0.0.0/0"
        and r.get("State") == "active"
        for table in tables
        for r in table["Routes"]
    )

    nat_ok = not any(
        n["State"] not in ["deleted", "failed"]
        for n in nat
    )

    app_tables = [
        t for t in tables
        if any(
            tag["Key"] == "Name"
            and tag["Value"] == "utc-app-dev-app-rt"
            for tag in t.get("Tags", [])
        )
    ]

    s3_ok = len(app_tables) == 1 and any(
        e["ServiceName"] == f"com.amazonaws.{REGION}.s3"
        and e["VpcEndpointType"] == "Gateway"
        and e["State"] == "available"
        and app_tables[0]["RouteTableId"] in e["RouteTableIds"]
        and any(
            r.get("GatewayId") == e["VpcEndpointId"]
            and r.get("DestinationPrefixListId")
            and r.get("State") == "active"
            for r in app_tables[0]["Routes"]
        )
        for e in endpoints
    )

    print(f"Internet Gateway: {'PASS' if igw_ok else 'FAIL'}")
    print(f"NAT Gateway disabled: {'PASS' if nat_ok else 'FAIL'}")
    print(f"TC-009 - S3 Gateway Endpoint: {'PASS' if s3_ok else 'FAIL'}")

    return igw_ok and nat_ok and s3_ok



def verify_security_groups():
    groups = aws_cli(
        "ec2", "describe-security-groups",
        "--filters", f"Name=vpc-id,Values={VPC_ID}"
    )["SecurityGroups"]

    by_name = {g["GroupName"]: g for g in groups}

    alb = by_name["utc-app-dev-alb-sg"]
    app = by_name["utc-app-dev-app-sg"]
    rds = by_name["utc-app-dev-rds-sg"]

    endpoints = [
        g for g in groups
        if g["GroupName"].startswith("utc-app-dev-vpce-")
    ]

    def allows(group, port, source, direction="IpPermissions"):
        for rule in group[direction]:
            if (
                rule["IpProtocol"] == "tcp"
                and rule.get("FromPort") == port
                and rule.get("ToPort") == port
            ):
                sources = {
                    p["GroupId"]
                    for p in rule.get("UserIdGroupPairs", [])
                }
                sources.update(
                    p["CidrIp"]
                    for p in rule.get("IpRanges", [])
                )

                if source in sources:
                    return True

        return False

    alb_ok = (
        allows(alb, 80, "0.0.0.0/0")
        and allows(alb, 443, "0.0.0.0/0")
        and allows(
            alb, 3000, app["GroupId"],
            "IpPermissionsEgress"
        )
    )

    app_ok = (
        allows(app, 3000, alb["GroupId"])
        and allows(
            app, 5432, rds["GroupId"],
            "IpPermissionsEgress"
        )
    )

    rds_ok = allows(rds, 5432, app["GroupId"])

    endpoint_ok = (
        len(endpoints) == 1
        and allows(endpoints[0], 443, app["GroupId"])
        and allows(
            app, 443, endpoints[0]["GroupId"],
            "IpPermissionsEgress"
        )
        and not endpoints[0]["IpPermissionsEgress"]
    )

    results = {
        "ALB security group": alb_ok,
        "Application security group": app_ok,
        "RDS security group": rds_ok,
        "Endpoint security group": endpoint_ok
    }

    for name, passed in results.items():
        print(f"{name}: {'PASS' if passed else 'FAIL'}")

    passed = all(results.values())

    print(f"TC-010 - Security Groups: {'PASS' if passed else 'FAIL'}")
    return passed



def verify_network_acls():
    subnets = aws_cli(
        "ec2", "describe-subnets",
        "--filters", f"Name=vpc-id,Values={VPC_ID}"
    )["Subnets"]

    acls = aws_cli(
        "ec2", "describe-network-acls",
        "--filters", f"Name=vpc-id,Values={VPC_ID}"
    )["NetworkAcls"]

    subnet_ids = {s["SubnetId"] for s in subnets}

    defaults = [
        acl for acl in acls
        if acl["IsDefault"]
    ]

    passed = False

    if len(defaults) == 1:
        acl = defaults[0]

        associated = {
            a["SubnetId"]
            for a in acl["Associations"]
        }

        expected_rules = {
            (100, False, "allow", "-1", "0.0.0.0/0"),
            (100, True, "allow", "-1", "0.0.0.0/0"),
            (32767, False, "deny", "-1", "0.0.0.0/0"),
            (32767, True, "deny", "-1", "0.0.0.0/0")
        }

        actual_rules = {
            (
                r["RuleNumber"],
                r["Egress"],
                r["RuleAction"],
                r["Protocol"],
                r["CidrBlock"]
            )
            for r in acl["Entries"]
            if "CidrBlock" in r
        }

        passed = (
            len(subnet_ids) == 9
            and associated == subnet_ids
            and actual_rules == expected_rules
        )

    print(f"TC-011 - Network ACL: {'PASS' if passed else 'FAIL'}")
    return passed



def verify_terraform():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    terraform_dir = root / "envs" / "dev"

    result = subprocess.run(
        ["terraform", "validate", "-no-color"],
        cwd=terraform_dir,
        capture_output=True,
        text=True
    )

    passed = result.returncode == 0

    print(f"TC-012 - Terraform validation: {'PASS' if passed else 'FAIL'}")

    if not passed:
        print(result.stdout)
        print(result.stderr)

    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Verify UTC DEV network configuration"
    )
    parser.add_argument(
        "--vpc-id",
        required=True,
        help="AWS VPC ID to verify"
    )
    args = parser.parse_args()
    VPC_ID = args.vpc_id

    try:
        results = [verify_vpc(), verify_subnets(), verify_dns(), verify_routes(), verify_gateways(), verify_security_groups(), verify_network_acls(), verify_terraform()]
        sys.exit(0 if all(results) else 1)
    except subprocess.CalledProcessError as error:
        print(
            f"ERROR: {error.stderr.strip() or str(error)}",
            file=sys.stderr
        )
        sys.exit(1)
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        sys.exit(1)
