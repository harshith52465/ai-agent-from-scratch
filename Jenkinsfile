pipeline {
    agent { label 'rapt-server' }   
    parameters {
        string(name: 'REPO_URL', defaultValue: 'https://github.com/raptai/rapt-governance.git', description: 'Git repo URL')
        string(name: 'BRANCH', defaultValue: 'feature/frontend-remove-mock-features-and-ui-updates', description: 'Branch to check out')
        string(name: 'APP_DIR', defaultValue: '/opt/rapt-governance', description: 'Fixed folder for the repo (keeps config.yaml, frontend/.env, .venv, logs between builds)')
    }

    stages {

        stage('Step 1: Clone Repo') {
            steps {
                sh '''
                    set -e
                    if [ ! -d "$APP_DIR/.git" ]; then
                        sudo mkdir -p "$APP_DIR"
                        sudo chown "$(id -u):$(id -g)" "$APP_DIR"
                        git clone "$REPO_URL" "$APP_DIR"
                    fi
                    cd "$APP_DIR"
                    git fetch --all --prune
                    git checkout "$BRANCH"
                    git pull --ff-only origin "$BRANCH"
                '''
            }
        }

        stage('Step 2: setup services') {
            steps {
                withCredentials([
                    string(credentialsId: 'rapt-db-password',    variable: 'DB_PASSWORD'),
                    string(credentialsId: 'rapt-dockerhub-user', variable: 'DOCKERHUB_USER'),
                    string(credentialsId: 'rapt-hf-token',       variable: 'HF_TOKEN')
                ]) {
                    sh '''
                        cd "$APP_DIR"
                        chmod +x setup.sh
                        sudo DB_PASSWORD="$DB_PASSWORD" DOCKERHUB_USER="$DOCKERHUB_USER" HF_TOKEN="$HF_TOKEN" ./setup.sh
                    '''
                }
            }
        }

        stage('Step 3: Start services') {
            steps {
                withEnv(['JENKINS_NODE_COOKIE=dontKillMe', 'BUILD_ID=dontKillMe']) {
                    sh '''
                        cd "$APP_DIR"
                        sudo HOST=0.0.0.0 ./run_services.sh start
                        sleep 10
                        sudo ./run_services.sh status
                    '''
                }
            }
        }
    }

    post {
        success { echo 'Done. Open http://<server IP>:5173, then do the Step 5 manual tasks.' }
        failure { echo 'Failed. Check setup.log and logs/<service>.log in APP_DIR, fix the cause and re-run.' }
    }
}