#!/bin/bash
set -eu
bucket=$(aws cloudformation describe-stacks --stack-name forecast-lab-data --query "Stacks[0].Outputs[?OutputKey=='Uploads'].OutputValue | [0]" --output text)
read -r subnet vpc <<< "$(aws ec2 describe-subnets --filters Name=default-for-az,Values=true Name=map-public-ip-on-launch,Values=true --query 'Subnets[0].[SubnetId,VpcId]' --output text)"
test "$subnet" != None
image=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 --query Parameter.Value --output text)
digest=$(.venv/bin/python package_app.py)
aws s3 cp forecast.zip "s3://$bucket/forecast-host/$digest.zip" --only-show-errors
aws cloudformation create-stack --stack-name forecast-lab-host --template-body file://stack.yaml --capabilities CAPABILITY_IAM --tags Key=Expiry,Value=2026-12-25 --parameters ParameterKey=Prefix,ParameterValue=forecast-host ParameterKey=Expiry,ParameterValue=2026-12-25 ParameterKey=Vpc,ParameterValue="$vpc" ParameterKey=Subnet,ParameterValue="$subnet" ParameterKey=Image,ParameterValue="$image" ParameterKey=ArtifactBucket,ParameterValue="$bucket" ParameterKey=Digest,ParameterValue="$digest" --query 'StackId != `null`'
