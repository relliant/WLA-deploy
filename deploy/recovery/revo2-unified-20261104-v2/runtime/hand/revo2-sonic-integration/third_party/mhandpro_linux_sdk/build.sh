#!/bin/bash
echo start compile test application

pwd

x64_flag=0
arm64_flag=1

no_run=0
running=1

# Get the system architecture using uname -m 
arch=$(uname -m) 
# Check if the architecture is x64 or arm64 
if [ "$arch" == "x86_64" ]; then 
  echo "The system is x64 architecture" 
  # Set the build flag based on the desired architecture
  build_flag=$x64_flag
elif [ "$arch" == "aarch64" ]; then 
  echo "The system is arm64 architecture" 
  build_flag=$arm64_flag
else echo "Unknown architecture: $arch" 
fi

# Set command running or not
cmd_flag=$running

COMPILE="g++"
OUTPUT="./bin/x64/main"
ALL_SOURCE="main.cpp libCodeTest.cpp"
LIB_FLAGS="-ldl -pthread -std=c++17"

# Check the value of the build flag and choose the appropriate compiler
if [ $build_flag -eq $arm64_flag ]; then
  # arm64 compilation
  OUTPUT="./bin/arm64/main"
  echo "Using arm64 compiler: $OUTPUT"
else
  # x64 compilation
  OUTPUT="./bin/x64/main"
  echo "Using x64 compiler: $OUTPUT"
fi

commandOfCompiler="$COMPILE -o $OUTPUT $ALL_SOURCE $LIB_FLAGS"

echo "running command: $commandOfCompiler"

if [ $cmd_flag -eq $running ]; then
  # running the complie command
  eval $commandOfCompiler
  compiler_status=$?

  # outout result
  if [ $compiler_status -eq 0 ]; then
      echo "compiler result : succeed!"
  else
      echo "compiler fail, fail code : $compiler_status"
      echo "exit shell"
      exit 1
  fi
else
  # don't run the complie command
  echo "won't run the complie command"
fi

file=$OUTPUT

if [ -e "$file" ]; then
        echo "file $file exist"
else
        echo "file $file no exist"
        echo "exit shell"
        exit 1
fi

commandOfRunning="$OUTPUT"
echo "running command: $commandOfRunning"

if [ $cmd_flag -eq 1 ]; then
  # running the complie command
  eval $commandOfRunning
  run_status=$?

  # outout result
  if [ $run_status -eq 0 ]; then
      echo "compiler result : succeed!"
  else
      echo "compiler fail, fail code : $run_status"
      echo "exit shell"
      exit 1
  fi
else
  # don't run the complie command
  echo "won't run the application command"
fi

