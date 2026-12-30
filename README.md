# Jarvis OpenRouter

Assistente de voz para Windows, em português do Brasil, que funciona com uma chave do OpenRouter.

> **Esta é uma versão modificada.** Não é o Jarvis original. Foi adaptada por Neidson Lima, do canal Bora Criar com IA, a partir do projeto [JARVIS-OS-V.2](https://github.com/MAL19INDUSTRIES/JARVIS-OS-V.2), de licença MIT. As atualizações desta versão saem aqui.

## O que mudou

- Aceita chave do OpenRouter, além da chave do Google Gemini.
- Deixa escolher o modelo de voz: Google, OpenAI, xAI, ElevenLabs ou Alibaba.
- Mostra na tela o modelo em uso e o gasto da voz.
- Tem um botão para trocar o seu nome.
- Fala em português do Brasil por padrão.
- Instala e liga pelo mesmo arquivo: **Ligar Jarvis**.

## Como instalar no Windows

Passo a passo com imagens e download pronto: **[página da aula 1](https://boracriarcomia.github.io/jarvis-openrouter/)**. Ou siga por aqui:

1. Instale o **Python 3.15** pelo site [python.org](https://www.python.org/downloads/). Na primeira tela, marque **Add python.exe to PATH**.
2. Nesta página, clique em **Code** e depois em **Download ZIP**.
3. Clique uma vez no arquivo baixado, depois em **Extrair tudo** e em **Extrair**.
4. Abra a pasta extraída e dê dois cliques em **Ligar Jarvis**. Na primeira vez, ele baixa as peças. Pode levar uns 10 minutos.
5. Cole a sua chave do OpenRouter e clique em **Ligar o Jarvis**.
6. Escolha o modelo e a voz. Para começar, use o Gemini Live 1.
7. Escreva o seu nome e comece a conversar.

## A chave e o gasto

- Crie a sua em [openrouter.ai/settings/keys](https://openrouter.ai/settings/keys), com um limite de gasto.
- O programa é gratuito. A conversa é paga com o seu saldo no OpenRouter.
- Em um teste real, uma conversa de cerca de 1 minuto com o Gemini Live 1 gastou US$ 0,03. O valor muda conforme o modelo e o tempo de uso.
- Alguns modelos cobram por minuto ligado, mesmo em silêncio. Feche o Jarvis quando terminar.

## Cuidados

- A chave é como uma senha. Nunca mostre em vídeo nem envie para o GitHub.
- O Jarvis pode abrir programas e mexer em arquivos. Leia cada pedido de confirmação antes de aceitar.
- Este projeto não tem ligação com o OpenRouter, o Google nem os outros serviços citados.

## O que já foi testado

Instalação do zero no Windows 11 com Python 3.15.3, conversa por voz com o Gemini Live 1, troca de nome e abertura de programas. Os outros modelos de voz ainda não foram testados em conversa real.

## Licença

MIT. A licença e o crédito do autor original estão em [LICENSE](LICENSE).
