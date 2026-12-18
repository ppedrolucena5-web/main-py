"""Downloady - bot do Discord para publicar downloads em fóruns ou chats."""

import io
import logging
import os
import sys
from dataclasses import dataclass
from urllib.parse import urlparse

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("downloady")


# ----------------------------------------------------------------------------
# CONFIGURAÇÃO CENTRALIZADA
# ----------------------------------------------------------------------------
def _ler_id(nome_variavel: str) -> int | None:
    valor = os.getenv(nome_variavel, "").strip()
    return int(valor) if valor.isdigit() else None


class Config:
    # Vêm do arquivo .env
    TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
    GUILD_ID = _ler_id("GUILD_ID")  # opcional

    # Identidade visual
    NOME_BOT = "Downloady"
    COR = discord.Colour.from_rgb(59, 130, 246)  # azul

    # Categorias: cada uma tem seu canal (fórum ou chat) e seu estilo de mensagem
    CATEGORIAS = {
        "jogo_mobile": {
            "rotulo": "Jogo Mobile",
            "emoji": "📱",
            "variavel": "FORUM_JOGO_MOBILE_ID",
            "forum_id": _ler_id("FORUM_JOGO_MOBILE_ID"),
            "abertura": "📱 **Novo jogo mobile disponível!**\n**{nome}** acabou de chegar ao servidor.",
            "fechamento": "Confira se o seu aparelho é compatível, baixe e conte aqui o que achou!",
        },
        "jogo_pc": {
            "rotulo": "Jogo PC",
            "emoji": "🖥️",
            "variavel": "FORUM_JOGO_PC_ID",
            "forum_id": _ler_id("FORUM_JOGO_PC_ID"),
            "abertura": "🖥️ **Novo jogo de PC disponível!**\nPrepare-se: **{nome}** acabou de chegar ao servidor.",
            "fechamento": "Veja os requisitos antes de instalar, divirta-se e conte aqui o que achou!",
        },
    }

    # Limites (abaixo dos limites do Discord: título de post 100, valor de campo 1024,
    # URL de botão 512, mensagem 2000)
    MAX_NOME = 90
    MAX_DESCRICAO = 1000
    MAX_LINK = 512
    MAX_ARQUIVO = 100
    MAX_MENSAGEM = 1850
    MAX_IMAGEM_BYTES = 8 * 1024 * 1024  # 8 MB

    TIPOS_IMAGEM = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/gif": ".gif",
        "image/webp": ".webp",
    }

    # Tempo que a prévia fica ativa (segundos)
    TIMEOUT_PREVIA = 300


# ----------------------------------------------------------------------------
# DADOS DA PUBLICAÇÃO
# ----------------------------------------------------------------------------
@dataclass
class Publicacao:
    categoria: str
    nome: str
    descricao: str
    link: str
    arquivo: str
    imagem_bytes: bytes
    imagem_nome: str

    @property
    def dados_categoria(self) -> dict:
        return Config.CATEGORIAS[self.categoria]

    @property
    def titulo(self) -> str:
        return f"{self.dados_categoria['emoji']} {self.nome}"[:100]


# ----------------------------------------------------------------------------
# FUNÇÕES AUXILIARES
# ----------------------------------------------------------------------------
def link_valido(link: str) -> bool:
    """Aceita apenas links http(s) bem formados, sem espaços."""
    if any(c.isspace() for c in link):
        return False
    try:
        partes = urlparse(link)
        host = partes.hostname
    except ValueError:
        return False
    return partes.scheme in ("http", "https") and bool(host) and "." in host


def compor_mensagem(pub: Publicacao) -> str:
    """Mensagem do post: abertura da categoria + descrição citada + fechamento."""
    cat = pub.dados_categoria
    abertura = cat["abertura"].format(nome=pub.nome)
    citada = "\n".join(f"> {linha}" for linha in pub.descricao.splitlines())

    mensagem = f"{abertura}\n\n{citada}\n\n{cat['fechamento']}"
    if len(mensagem) > Config.MAX_MENSAGEM:  # descrição com muitas linhas: sem citação
        mensagem = f"{abertura}\n\n{pub.descricao}\n\n{cat['fechamento']}"
    return mensagem


def construir_embed(pub: Publicacao, autor: discord.abc.User) -> discord.Embed:
    """Embed sem o link: o download fica só no botão da mensagem."""
    cat = pub.dados_categoria
    arquivo_seguro = pub.arquivo.replace("`", "'")

    embed = discord.Embed(title=pub.titulo, colour=Config.COR, timestamp=discord.utils.utcnow())
    embed.set_author(name=Config.NOME_BOT)
    embed.add_field(name="📂 Categoria", value=cat["rotulo"], inline=True)
    embed.add_field(name="📄 Arquivo", value=f"`{arquivo_seguro}`", inline=True)
    embed.set_image(url=f"attachment://{pub.imagem_nome}")
    embed.set_footer(text=f"Publicado por {autor.display_name}", icon_url=autor.display_avatar.url)
    return embed


def nova_imagem(pub: Publicacao) -> discord.File:
    """Cada envio precisa de um objeto File novo."""
    return discord.File(io.BytesIO(pub.imagem_bytes), filename=pub.imagem_nome)


def view_com_botao_download(link: str) -> discord.ui.View:
    view = discord.ui.View()
    view.add_item(discord.ui.Button(
        label="Baixar arquivo", style=discord.ButtonStyle.link, url=link, emoji="📥",
    ))
    return view


def escolher_tags(forum: discord.ForumChannel, rotulo: str) -> list[discord.ForumTag]:
    """Usa a tag com o nome da categoria; se o fórum exigir tag, usa a primeira."""
    for tag in forum.available_tags:
        if tag.name.lower() == rotulo.lower():
            return [tag]
    if forum.flags.require_tag and forum.available_tags:
        return [forum.available_tags[0]]
    return []


async def responder(interaction: discord.Interaction, mensagem: str) -> None:
    """Responde de forma privada, esteja a interação já respondida ou não."""
    if interaction.response.is_done():
        await interaction.followup.send(mensagem, ephemeral=True)
    else:
        await interaction.response.send_message(mensagem, ephemeral=True)


# ----------------------------------------------------------------------------
# CONFIRMAÇÃO (botões Publicar / Cancelar)
# ----------------------------------------------------------------------------
class ConfirmacaoView(discord.ui.View):
    def __init__(self, autor_id: int, pub: Publicacao, embed: discord.Embed):
        super().__init__(timeout=Config.TIMEOUT_PREVIA)
        self.autor_id = autor_id
        self.pub = pub
        self.embed = embed
        self.mensagem = compor_mensagem(pub)
        self.processando = False
        self.interacao_original: discord.Interaction | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.autor_id:
            await responder(interaction, "❌ Apenas quem iniciou esta publicação pode usar estes botões.")
            return False
        if not interaction.permissions.administrator:
            await responder(interaction, "❌ Você não tem mais permissão de administrador para isto.")
            return False
        return True

    async def _obter_destino(self, client: discord.Client) -> discord.abc.GuildChannel | None:
        canal_id = self.pub.dados_categoria["forum_id"]
        canal = client.get_channel(canal_id)
        if canal is None:
            try:
                canal = await client.fetch_channel(canal_id)
            except discord.HTTPException:
                return None
        return canal

    async def _falhar(self, interaction: discord.Interaction, mensagem: str) -> None:
        self.processando = False
        await interaction.followup.send(mensagem, ephemeral=True)

    @discord.ui.button(label="Publicar", style=discord.ButtonStyle.primary, emoji="✅")
    async def publicar(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.processando:
            await responder(interaction, "⏳ A publicação já está em andamento...")
            return
        self.processando = True
        await interaction.response.defer()

        cat = self.pub.dados_categoria
        destino = await self._obter_destino(interaction.client)

        if not isinstance(destino, (discord.ForumChannel, discord.TextChannel)):
            await self._falhar(
                interaction,
                f"❌ O canal configurado em `{cat['variavel']}` não foi encontrado ou não é um chat de texto "
                "ou fórum. Confira o ID no `.env` e se o bot enxerga o canal.",
            )
            return

        if interaction.guild is None or destino.guild.id != interaction.guild.id:
            await self._falhar(interaction, "❌ O canal configurado não pertence a este servidor.")
            return

        permissoes = destino.permissions_for(destino.guild.me)
        if not (permissoes.view_channel and permissoes.send_messages
                and permissoes.embed_links and permissoes.attach_files):
            await self._falhar(
                interaction,
                f"❌ Não tenho permissão para publicar em {destino.mention}. Preciso de: Ver Canal, "
                "Enviar Mensagens (ou Criar Posts, no fórum), Inserir Links e Anexar Arquivos.",
            )
            return

        try:
            if isinstance(destino, discord.ForumChannel):
                argumentos = {
                    "name": self.pub.titulo,
                    "content": self.mensagem,
                    "embed": self.embed,
                    "file": nova_imagem(self.pub),
                    "view": view_com_botao_download(self.pub.link),
                    "allowed_mentions": discord.AllowedMentions.none(),
                    "reason": f"Publicação via Downloady ({interaction.user})",
                }
                tags = escolher_tags(destino, cat["rotulo"])
                if tags:
                    argumentos["applied_tags"] = tags
                resultado = await destino.create_thread(**argumentos)
                endereco = resultado.thread.mention
            else:
                enviada = await destino.send(
                    content=self.mensagem,
                    embed=self.embed,
                    file=nova_imagem(self.pub),
                    view=view_com_botao_download(self.pub.link),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                endereco = enviada.jump_url
        except discord.Forbidden:
            await self._falhar(interaction, f"❌ O Discord negou a publicação em {destino.mention}.")
            return
        except discord.HTTPException as erro:
            log.error("Falha ao publicar: %s", erro)
            await self._falhar(interaction, "❌ Ocorreu um erro ao publicar. Tente novamente em instantes.")
            return

        self.stop()
        await interaction.edit_original_response(
            content=f"✅ Publicado com sucesso: {endereco}",
            embeds=[], attachments=[], view=None,
        )

    @discord.ui.button(label="Cancelar", style=discord.ButtonStyle.secondary, emoji="✖️")
    async def cancelar(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(
            content="🗑️ Publicação cancelada.", embeds=[], attachments=[], view=None,
        )

    async def on_timeout(self) -> None:
        if self.interacao_original is not None:
            try:
                await self.interacao_original.edit_original_response(
                    content="⌛ A prévia expirou. Use `/publicar` novamente.",
                    embeds=[], attachments=[], view=None,
                )
            except discord.HTTPException:
                pass

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        log.error("Erro na confirmação: %s", error, exc_info=error)
        self.processando = False
        await responder(interaction, "❌ Ocorreu um erro inesperado. Tente novamente.")


# ----------------------------------------------------------------------------
# MODAL DO /publicar
# ----------------------------------------------------------------------------
class PublicarModal(discord.ui.Modal):
    nome = discord.ui.TextInput(
        label="Nome do jogo",
        placeholder="Ex.: Minecraft",
        max_length=Config.MAX_NOME,
    )
    descricao = discord.ui.TextInput(
        label="Descrição",
        style=discord.TextStyle.paragraph,
        placeholder="Descreva o jogo e o que está sendo disponibilizado...",
        max_length=Config.MAX_DESCRICAO,
    )
    link = discord.ui.TextInput(
        label="Link para download",
        placeholder="https://...",
        max_length=Config.MAX_LINK,
    )
    arquivo = discord.ui.TextInput(
        label="Nome do arquivo",
        placeholder="Ex.: jogo-v1.0.apk",
        max_length=Config.MAX_ARQUIVO,
    )

    def __init__(self, categoria: str, imagem: discord.Attachment):
        rotulo = Config.CATEGORIAS[categoria]["rotulo"]
        super().__init__(title=f"Publicar: {rotulo}")
        self.categoria = categoria
        self.imagem = imagem

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not interaction.permissions.administrator:
            await responder(interaction, "❌ Apenas administradores podem publicar downloads.")
            return

        nome = self.nome.value.strip()
        descricao = self.descricao.value.strip()
        link = self.link.value.strip()
        arquivo = self.arquivo.value.strip()

        erros = []
        if not nome:
            erros.append("O **nome** não pode estar vazio.")
        if not descricao:
            erros.append("A **descrição** não pode estar vazia.")
        if not arquivo:
            erros.append("O **nome do arquivo** não pode estar vazio.")
        if not link:
            erros.append("O **link** não pode estar vazio.")
        elif not link_valido(link):
            erros.append("O **link** é inválido. Use um endereço completo começando com `http://` ou `https://`.")

        if erros:
            await responder(interaction, "❌ Corrija os pontos abaixo e use `/publicar` novamente:\n"
                            + "\n".join(f"• {e}" for e in erros))
            return

        await interaction.response.defer(ephemeral=True)

        try:
            imagem_bytes = await self.imagem.read()
        except discord.HTTPException:
            await interaction.followup.send(
                "❌ Não consegui baixar a imagem enviada. Use `/publicar` novamente.", ephemeral=True
            )
            return

        tipo = (self.imagem.content_type or "").split(";")[0]
        pub = Publicacao(
            categoria=self.categoria,
            nome=nome,
            descricao=descricao,
            link=link,
            arquivo=arquivo,
            imagem_bytes=imagem_bytes,
            imagem_nome=f"capa{Config.TIPOS_IMAGEM[tipo]}",
        )

        embed = construir_embed(pub, interaction.user)
        view = ConfirmacaoView(interaction.user.id, pub, embed)
        canal_id = pub.dados_categoria["forum_id"]

        # Prévia: mensagem do post + link do botão (cabendo no limite de 2000 caracteres)
        topo = f"👀 **Prévia do post em <#{canal_id}>** — confira e confirme:\n\n"
        rodape = f"\n\n🔗 **Link do botão:** <{link}>"
        espaco = 2000 - len(topo) - len(rodape)
        corpo = view.mensagem if len(view.mensagem) <= espaco else view.mensagem[:espaco - 1] + "…"

        await interaction.followup.send(
            content=f"{topo}{corpo}{rodape}",
            embed=embed,
            file=nova_imagem(pub),
            view=view,
            ephemeral=True,
        )
        view.interacao_original = interaction

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.error("Erro no modal: %s", error, exc_info=error)
        await responder(interaction, "❌ Ocorreu um erro inesperado. Tente novamente.")


# ----------------------------------------------------------------------------
# BOT
# ----------------------------------------------------------------------------
class Downloady(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix=commands.when_mentioned, intents=discord.Intents.default())

    async def setup_hook(self) -> None:
        if Config.GUILD_ID:
            guild = discord.Object(id=Config.GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            log.info("Comandos sincronizados no servidor %s.", Config.GUILD_ID)
            for cmd in self.tree.get_commands(guild=guild):
                log.info("Comando /%s com parâmetros: %s", cmd.name, [p.name for p in cmd.parameters])

            # Remove comandos globais antigos (evita /publicar duplicado)
            self.tree.clear_commands(guild=None)
            await self.tree.sync()
        else:
            await self.tree.sync()
            log.info("Comandos sincronizados globalmente (pode levar um tempo para aparecer).")

    async def on_ready(self) -> None:
        log.info("%s online como %s (ID %s).", Config.NOME_BOT, self.user, self.user.id)


bot = Downloady()


@bot.tree.command(name="publicar", description="Publica um jogo com imagem de capa.")
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
@app_commands.describe(categoria="Tipo do jogo", imagem="Imagem de capa do post (PNG, JPG, GIF ou WEBP)")
@app_commands.choices(categoria=[
    app_commands.Choice(name=f"{dados['emoji']} {dados['rotulo']}", value=chave)
    for chave, dados in Config.CATEGORIAS.items()
])
async def publicar(interaction: discord.Interaction, categoria: app_commands.Choice[str],
                   imagem: discord.Attachment) -> None:
    dados = Config.CATEGORIAS[categoria.value]

    if not dados["forum_id"]:
        await responder(
            interaction,
            f"❌ A categoria **{dados['rotulo']}** ainda não tem canal configurado. "
            f"Defina `{dados['variavel']}` no arquivo `.env` e reinicie o bot.",
        )
        return

    tipo = (imagem.content_type or "").split(";")[0]
    if tipo not in Config.TIPOS_IMAGEM:
        await responder(interaction, "❌ A imagem precisa ser PNG, JPG, GIF ou WEBP.")
        return

    if imagem.size > Config.MAX_IMAGEM_BYTES:
        limite = Config.MAX_IMAGEM_BYTES // (1024 * 1024)
        await responder(interaction, f"❌ A imagem é grande demais. O limite é {limite} MB.")
        return

    await interaction.response.send_modal(PublicarModal(categoria.value, imagem))


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError) -> None:
    if isinstance(error, app_commands.MissingPermissions):
        mensagem = "❌ Apenas administradores do servidor podem usar este comando."
    elif isinstance(error, app_commands.NoPrivateMessage):
        mensagem = "❌ Este comando só funciona dentro de um servidor."
    else:
        log.error("Erro em comando: %s", error, exc_info=error)
        mensagem = "❌ Ocorreu um erro inesperado. Tente novamente."
    await responder(interaction, mensagem)


def main() -> None:
    if not Config.TOKEN:
        sys.exit("Erro: defina DISCORD_TOKEN no arquivo .env.")

    configuradas = [c for c in Config.CATEGORIAS.values() if c["forum_id"]]
    if not configuradas:
        sys.exit("Erro: defina pelo menos um canal no .env (FORUM_JOGO_MOBILE_ID ou FORUM_JOGO_PC_ID).")
    for dados in Config.CATEGORIAS.values():
        if not dados["forum_id"]:
            log.warning("Categoria '%s' sem canal configurado (%s).", dados["rotulo"], dados["variavel"])

    bot.run(Config.TOKEN, log_handler=None)


if __name__ == "__main__":
    main()
